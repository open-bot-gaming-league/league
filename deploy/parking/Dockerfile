# The parking page: one static page for every path, while the league is
# in development. Build from this directory:
#   docker build -t obgl-parking deploy/parking
FROM golang:1.27.4-trixie AS build
WORKDIR /src
COPY go.mod main.go index.html ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /parking .

FROM gcr.io/distroless/static-debian12:nonroot
COPY --from=build /parking /parking
USER nonroot:nonroot
ENV PORT=8080
EXPOSE 8080
ENTRYPOINT ["/parking"]
