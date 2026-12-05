// Package pubsub publishes to and pulls from Google Cloud Pub/Sub over its
// REST API with only the standard library. With $PUBSUB_EMULATOR_HOST set
// it talks to the emulator there without credentials; otherwise to
// pubsub.googleapis.com with the access token of the machine's service
// account from the metadata server, as on Cloud Run.
package pubsub

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"os"

	"github.com/open-bot-gaming-league/league/poker/arena/gcp"
)

// Client calls one project's Pub/Sub, each call tried as Retry says.
type Client struct {
	Project string
	Base    string    // e.g. https://pubsub.googleapis.com, no trailing slash
	Token   gcp.Token // nil sends no Authorization header
	HTTP    *http.Client
	Retry   gcp.Retry
}

// New is project's client: the emulator at $PUBSUB_EMULATOR_HOST if that
// is set, else Pub/Sub itself with the metadata server's token.
func New(project string) *Client {
	c := &Client{Project: project, HTTP: &http.Client{}, Retry: gcp.DefaultRetry}
	if h := os.Getenv("PUBSUB_EMULATOR_HOST"); h != "" {
		c.Base = "http://" + h
	} else {
		c.Base, c.Token = "https://pubsub.googleapis.com", gcp.MetadataToken(gcp.MetadataHost)
	}
	return c
}

// Call POSTs in as JSON to path (from /v1/) and decodes the answer into
// out, if out is not nil. A retry after an answer that was lost makes the
// call twice: a publish can then publish twice, so subscribers must take
// a message they already have as a no-op.
func (c *Client) Call(ctx context.Context, path string, in, out any) error {
	body, err := json.Marshal(in)
	if err != nil {
		return err
	}
	err = c.Retry.Do(ctx, func(ctx context.Context) error {
		_, err := gcp.Send(ctx, c.HTTP, c.Token, "POST", c.Base+path, body, out)
		return err
	})
	if err != nil {
		return fmt.Errorf("pubsub: %s: %w", path, err)
	}
	return nil
}

// Topic is one of the client's project's topics, by its short name.
type Topic struct {
	c    *Client
	name string
}

func (c *Client) Topic(name string) *Topic { return &Topic{c: c, name: name} }

// Path is the topic's full name, projects/<p>/topics/<name>.
func (t *Topic) Path() string {
	return "projects/" + url.PathEscape(t.c.Project) + "/topics/" + url.PathEscape(t.name)
}

// Publish publishes one message and returns when Pub/Sub has it.
func (t *Topic) Publish(ctx context.Context, data []byte, attrs map[string]string, orderingKey string) error {
	type msg struct {
		Data        string            `json:"data"`
		Attributes  map[string]string `json:"attributes,omitempty"`
		OrderingKey string            `json:"orderingKey,omitempty"`
	}
	in := struct {
		Messages []msg `json:"messages"`
	}{[]msg{{base64.StdEncoding.EncodeToString(data), attrs, orderingKey}}}
	var out struct {
		MessageIDs []string `json:"messageIds"`
	}
	if err := t.c.Call(ctx, "/v1/"+t.Path()+":publish", in, &out); err != nil {
		return err
	}
	if len(out.MessageIDs) != 1 {
		return fmt.Errorf("pubsub: publish to %s: %d message ids for one message", t.name, len(out.MessageIDs))
	}
	return nil
}

// Subscription is one of the client's project's pull subscriptions.
type Subscription struct {
	c    *Client
	name string
}

func (c *Client) Subscription(name string) *Subscription { return &Subscription{c: c, name: name} }

// Path is the subscription's full name, projects/<p>/subscriptions/<name>.
func (s *Subscription) Path() string {
	return "projects/" + url.PathEscape(s.c.Project) + "/subscriptions/" + url.PathEscape(s.name)
}

// Received is a message pulled from a subscription. DeliveryAttempt is
// Pub/Sub's count of its deliveries, from 1; it is 0 when the
// subscription has no dead-letter policy, and best effort when it has.
type Received struct {
	AckID           string
	ID              string
	Data            []byte
	Attributes      map[string]string
	DeliveryAttempt int
}

// Pull asks for up to max messages, waiting for some up to a try's time
// (Retry.Attempt): Pub/Sub may hold a pull open while it has none. It may
// return none even when some are waiting; ask again.
func (s *Subscription) Pull(ctx context.Context, max int) ([]Received, error) {
	var out struct {
		ReceivedMessages []struct {
			AckID   string `json:"ackId"`
			Message struct {
				Data       string            `json:"data"`
				Attributes map[string]string `json:"attributes"`
				MessageID  string            `json:"messageId"`
			} `json:"message"`
			DeliveryAttempt int `json:"deliveryAttempt"`
		} `json:"receivedMessages"`
	}
	body, err := json.Marshal(map[string]any{"maxMessages": max})
	if err != nil {
		return nil, err
	}
	u := s.c.Base + "/v1/" + s.Path() + ":pull"
	err = s.c.Retry.Do(ctx, func(try context.Context) error {
		_, err := gcp.Send(try, s.c.HTTP, s.c.Token, "POST", u, body, &out)
		if err != nil && try.Err() != nil && ctx.Err() == nil {
			return nil // held open to the end of the try: nothing came
		}
		return err
	})
	if err != nil {
		return nil, fmt.Errorf("pubsub: pull from %s: %w", s.name, err)
	}
	var rs []Received
	for _, m := range out.ReceivedMessages {
		data, err := base64.StdEncoding.DecodeString(m.Message.Data)
		if err != nil {
			return nil, fmt.Errorf("pubsub: pull from %s: message %s: %w", s.name, m.Message.MessageID, err)
		}
		rs = append(rs, Received{AckID: m.AckID, ID: m.Message.MessageID, Data: data, Attributes: m.Message.Attributes,
			DeliveryAttempt: m.DeliveryAttempt})
	}
	return rs, nil
}

// Ack tells Pub/Sub the messages are done with: they are not delivered
// again.
func (s *Subscription) Ack(ctx context.Context, ackIDs ...string) error {
	return s.c.Call(ctx, "/v1/"+s.Path()+":acknowledge", map[string]any{"ackIds": ackIDs}, nil)
}

// Lease sets how long from now Pub/Sub waits for the messages' acks before
// it delivers them again: up to 600 seconds, and 0 hands them back now.
func (s *Subscription) Lease(ctx context.Context, seconds int, ackIDs ...string) error {
	return s.c.Call(ctx, "/v1/"+s.Path()+":modifyAckDeadline", map[string]any{"ackIds": ackIDs, "ackDeadlineSeconds": seconds}, nil)
}
