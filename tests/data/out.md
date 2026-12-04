# Caddy routing

## Overview

![Routing diagram](out.svg)

## Routes

### srv0

HTTP server listening on `:443` (listener wrappers: `layer4`, `tls`).

| Type    | Host                 | Condition                                | Action                                                   | Upstream                           | Notes                                                            |
| ------- | -------------------- | ---------------------------------------- | -------------------------------------------------------- | ---------------------------------- | ---------------------------------------------------------------- |
| `tls`   | `legacy.example.com` |                                          | proxy                                                    | `10.0.0.5:443`                     | layer4 listener wrapper, before TLS termination; TLS passthrough |
| `https` | `app.example.com`    | path `/api/*`                            | reverse proxy                                            | `10.0.0.11:8080`, `10.0.0.12:8080` | strip prefix `/api`; load balancing `least_conn`                 |
| `https` | `app.example.com`    | *otherwise*                              | reverse proxy                                            | `localhost:3000`                   |                                                                  |
| `https` | `admin.example.com`  | remote_ip `192.168.0.0/16`, `10.0.0.0/8` | reverse proxy                                            | `https://10.0.0.20:8443`           | basic auth                                                       |
| `https` | `admin.example.com`  | *otherwise*                              | respond 403 `Forbidden`                                  |                                    |                                                                  |
| `https` | `old.example.com`    |                                          | redirect 308 `https://app.example.com{http.request.uri}` |                                    |                                                                  |
| `https` | `*.example.com`      |                                          | abort                                                    |                                    |                                                                  |

### srv1

HTTP server listening on `:8080`.

| Type   | Host                   | Condition | Action        | Upstream             | Notes |
| ------ | ---------------------- | --------- | ------------- | -------------------- | ----- |
| `http` | `internal.example.com` |           | reverse proxy | `unix//run/app.sock` |       |

### mixed

Layer4 server listening on `:8443`.

| Type  | Host             | Condition | Action | Upstream         | Notes                                              |
| ----- | ---------------- | --------- | ------ | ---------------- | -------------------------------------------------- |
| `tls` | `db.example.com` |           | proxy  | `10.0.0.30:5432` | TLS terminated by Caddy; sends PROXY protocol `v2` |
| `ssh` | *any*            |           | proxy  | `10.0.0.40:22`   |                                                    |

### dns

Layer4 server listening on `udp/:53`.

| Type  | Host  | Condition | Action | Upstream                           | Notes |
| ----- | ----- | --------- | ------ | ---------------------------------- | ----- |
| `udp` | *any* |           | proxy  | `udp/1.1.1.1:53`, `udp/8.8.8.8:53` |       |

## Upstreams

| Server        | Upstream                 | Request                            | Condition                                |
| ------------- | ------------------------ | ---------------------------------- | ---------------------------------------- |
| `1.1.1.1`     | `udp/1.1.1.1:53`         | `udp://:53`                        |                                          |
| `8.8.8.8`     | `udp/8.8.8.8:53`         | `udp://:53`                        |                                          |
| `10.0.0.5`    | `10.0.0.5:443`           | `tls://legacy.example.com:443`     |                                          |
| `10.0.0.11`   | `10.0.0.11:8080`         | `https://app.example.com`          | path `/api/*`                            |
| `10.0.0.12`   | `10.0.0.12:8080`         | `https://app.example.com`          | path `/api/*`                            |
| `10.0.0.20`   | `https://10.0.0.20:8443` | `https://admin.example.com`        | remote_ip `192.168.0.0/16`, `10.0.0.0/8` |
| `10.0.0.30`   | `10.0.0.30:5432`         | `tls://db.example.com:8443`        |                                          |
| `10.0.0.40`   | `10.0.0.40:22`           | `ssh://:8443`                      |                                          |
| `localhost`   | `localhost:3000`         | `https://app.example.com`          | *otherwise*                              |
| `unix socket` | `unix//run/app.sock`     | `http://internal.example.com:8080` |                                          |
