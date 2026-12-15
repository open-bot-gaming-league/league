# Parking page

A tiny static service that answers every path with one page: the league's
mark, a line saying it is under construction, and a link to the source on
GitHub. It shares no code with the league app and needs no credentials,
storage or other services.

- `index.html`: the page, with its style inline. No scripts, no requests to
  other sites, no analytics.
- `main.go`: the server. `Line` is the message and `Repo` the link; the
  word GitHub in `Line` links to `Repo`. Every GET or HEAD gets the page with
  200; other methods get 405. It listens on `$PORT` (8080 if unset).
- `main_test.go`: any path answers 200 with the page and the line, HEAD
  answers without a body, and the page names no address but `Repo`.

## Test and run locally

```sh
cd deploy/parking
go vet ./... && go test ./...
PORT=8090 go run .        # then open http://127.0.0.1:8090/
```

## Build the image

```sh
docker build -t obgl-parking deploy/parking
docker run --rm -p 8090:8080 obgl-parking
```

The build context is this directory only. The final image is
`gcr.io/distroless/static-debian12:nonroot` with one static binary.

## Deploy

Cloud Run, as a service of its own, public (the page holds nothing private):

```sh
gcloud builds submit deploy/parking --tag IMAGE
gcloud run deploy SERVICE --image IMAGE --allow-unauthenticated
```

Cache-Control is five minutes, so a changed line shows within about
five minutes of the new revision taking traffic.
