// Package storage reads objects from Google Cloud Storage over its JSON
// API with only the standard library: from the emulator at
// $STORAGE_EMULATOR_HOST (a URL) without credentials, else from
// storage.googleapis.com with the metadata server's token.
package storage

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena/gcp"
)

// Client reads objects, each call tried as Retry says.
type Client struct {
	Base  string    // e.g. https://storage.googleapis.com, no trailing slash
	Token gcp.Token // nil sends no Authorization header
	HTTP  *http.Client
	Retry gcp.Retry
}

// New is the emulator's client if $STORAGE_EMULATOR_HOST is set, else
// Cloud Storage's with the metadata server's token. A download of a big
// object needs more than the default retry's minute: each try of one has
// ten minutes.
func New() *Client {
	r := gcp.DefaultRetry
	r.Attempt, r.Budget = 10*time.Minute, 0
	c := &Client{HTTP: &http.Client{}, Retry: r}
	if h := os.Getenv("STORAGE_EMULATOR_HOST"); h != "" {
		c.Base = strings.TrimSuffix(h, "/")
	} else {
		c.Base, c.Token = "https://storage.googleapis.com", gcp.MetadataToken(gcp.MetadataHost)
	}
	return c
}

// Split is a gs://bucket/name URL's bucket and object name.
func Split(gs string) (bucket, name string, err error) {
	rest, ok := strings.CutPrefix(gs, "gs://")
	bucket, name, _ = strings.Cut(rest, "/")
	if !ok || bucket == "" {
		return "", "", fmt.Errorf("storage: %q is not gs://bucket/name", gs)
	}
	return bucket, name, nil
}

// Download writes the object to path, whole or not at all: each try
// writes a file beside it and renames it into place.
func (c *Client) Download(ctx context.Context, bucket, name, path string) error {
	u := c.Base + "/storage/v1/b/" + url.PathEscape(bucket) + "/o/" + url.PathEscape(name) + "?alt=media"
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	err := c.Retry.Do(ctx, func(ctx context.Context) error {
		resp, err := gcp.Open(ctx, c.HTTP, c.Token, "GET", u, nil)
		if err != nil {
			return err
		}
		defer resp.Body.Close()
		tmp := path + ".part"
		f, err := os.Create(tmp)
		if err != nil {
			return err
		}
		if _, err := io.Copy(f, resp.Body); err != nil {
			f.Close()
			os.Remove(tmp)
			return err
		}
		if err := f.Close(); err != nil {
			os.Remove(tmp)
			return err
		}
		return os.Rename(tmp, path)
	})
	if err != nil {
		return fmt.Errorf("storage: gs://%s/%s: %w", bucket, name, err)
	}
	return nil
}

// ErrNotFound is an object that is not there (404).
var ErrNotFound = errors.New("storage: no such object")

// Read is the object's bytes, at most max of them (a longer object is an
// error), or ErrNotFound if there is no such object.
func (c *Client) Read(ctx context.Context, bucket, name string, max int64) ([]byte, error) {
	u := c.Base + "/storage/v1/b/" + url.PathEscape(bucket) + "/o/" + url.PathEscape(name) + "?alt=media"
	var b []byte
	err := c.Retry.Do(ctx, func(ctx context.Context) error {
		resp, err := gcp.Open(ctx, c.HTTP, c.Token, "GET", u, nil)
		if err != nil {
			return err
		}
		defer resp.Body.Close()
		b, err = io.ReadAll(io.LimitReader(resp.Body, max+1))
		if err != nil {
			return err
		}
		if int64(len(b)) > max {
			return fmt.Errorf("storage: gs://%s/%s is over %d bytes", bucket, name, max)
		}
		return nil
	})
	var e *gcp.Error
	if errors.As(err, &e) && e.Status == 404 {
		return nil, ErrNotFound
	}
	if err != nil {
		return nil, fmt.Errorf("storage: gs://%s/%s: %w", bucket, name, err)
	}
	return b, nil
}
