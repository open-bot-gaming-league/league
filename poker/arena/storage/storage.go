// Package storage reads objects from Google Cloud Storage over its JSON
// API with only the standard library: from the emulator at
// $STORAGE_EMULATOR_HOST (a URL) without credentials, else from
// storage.googleapis.com with the metadata server's token.
package storage

import (
	"context"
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

// List is the names of the bucket's objects that start with prefix.
func (c *Client) List(ctx context.Context, bucket, prefix string) ([]string, error) {
	var names []string
	page := ""
	for {
		q := url.Values{"prefix": {prefix}, "fields": {"items(name),nextPageToken"}}
		if page != "" {
			q.Set("pageToken", page)
		}
		var out struct {
			Items []struct {
				Name string `json:"name"`
			} `json:"items"`
			NextPageToken string `json:"nextPageToken"`
		}
		u := c.Base + "/storage/v1/b/" + url.PathEscape(bucket) + "/o?" + q.Encode()
		err := c.Retry.Do(ctx, func(ctx context.Context) error {
			_, err := gcp.Send(ctx, c.HTTP, c.Token, "GET", u, nil, &out)
			return err
		})
		if err != nil {
			return nil, fmt.Errorf("storage: list gs://%s/%s: %w", bucket, prefix, err)
		}
		for _, it := range out.Items {
			names = append(names, it.Name)
		}
		if page = out.NextPageToken; page == "" {
			return names, nil
		}
	}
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

// DownloadPrefix writes every object under prefix into dir, each at its
// name less the prefix, and returns how many bytes in all. prefix should
// end in "/": a name that would leave dir is refused.
func (c *Client) DownloadPrefix(ctx context.Context, bucket, prefix, dir string) (int64, error) {
	names, err := c.List(ctx, bucket, prefix)
	if err != nil {
		return 0, err
	}
	if len(names) == 0 {
		return 0, fmt.Errorf("storage: nothing under gs://%s/%s", bucket, prefix)
	}
	var total int64
	for _, n := range names {
		rel := strings.TrimPrefix(n, prefix)
		if strings.HasSuffix(n, "/") { // a folder placeholder
			continue
		}
		local := filepath.Join(dir, filepath.FromSlash(rel))
		if r, err := filepath.Rel(dir, local); err != nil || rel == "" || r == "." || strings.HasPrefix(r, "..") {
			return 0, fmt.Errorf("storage: gs://%s/%s would land outside %s", bucket, n, dir)
		}
		if err := c.Download(ctx, bucket, n, local); err != nil {
			return 0, err
		}
		info, err := os.Stat(local)
		if err != nil {
			return 0, err
		}
		total += info.Size()
	}
	return total, nil
}
