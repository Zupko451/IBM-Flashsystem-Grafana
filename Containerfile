FROM docker.io/library/golang:1.24 AS build
RUN git clone https://github.com/IBM/spectrum-virtualize-exporter.git /src \
 && cd /src && git checkout 57116ba
WORKDIR /src
RUN CGO_ENABLED=0 go build -o /exporter .

FROM registry.access.redhat.com/ubi9/ubi-minimal
COPY --from=build /exporter /usr/local/bin/exporter
USER 1001
EXPOSE 9119
ENTRYPOINT ["/usr/local/bin/exporter"]
