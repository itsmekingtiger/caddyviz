# caddy vizualizer

CLI tools that visualize caddy's configuration into markdown table and mermaid diagram.

It organize which type(and destination) of request are proxyied to what services and servers.

Written in python and can use with `uvx`.

NOT targetted all configuration, but just reverse proxy and caddy-l4.

## Usage

```sh
curl localhost:2019/config/ | caddyviz > out.md

# or
caddy adapt --config /etc/caddy/Caddyfile | caddyviz > out.md

# with the diagram as an SVG file, linked from out.md
bat tests/data/example.json | caddyviz -o tests/data/out.md --svg tests/data/out.svg
```

```sh
curl localhost:2019/config/ | uvx --from . caddyviz > out.md
bat tests/data/example.json | uvx --from git+https://github.com/itsmekingtiger/caddyviz caddyviz
```

| Option           | Meaning                                                           |
| ---------------- | ----------------------------------------------------------------- |
| `-o`, `--output` | Write to this file instead of stdout                              |
| `--title`        | Document title (default `Caddy routing`)                          |
| `--svg FILE`     | Also draw the diagram as an SVG file (see below)                  |
| `--proxy-only`   | Show only proxied requests, not responses that Caddy sends itself |

## Output

See [example configuration](./tests/data/example.json) and [output](./tests/data/out.md).

The document has three parts.

- **Overview**: a mermaid flowchart. Listeners and hosts are on the left, upstreams on the right. Upstreams on the same server share a box. Dotted arrows are responses from Caddy itself (`respond`, redirect, abort, file server).
  Each kind of node has its own shape and color, and the diagram ends with a legend:

  | Node              | Shape               | Color        |
  | ----------------- | ------------------- | ------------ |
  | HTTP host         | rectangle           | blue         |
  | layer4 match      | hexagon             | orange       |
  | upstream          | double-sided box    | aqua         |
  | answered by Caddy | pill, dashed border | neutral gray |

- **Routes**: one table per server, in the order Caddy evaluates the routes.
- **Upstreams**: the reverse view. For each upstream, the requests that reach it.

A route table looks like this:

| Type    | Host                 | Condition                                | Action                  | Upstream                           | Notes                                                            |
| ------- | -------------------- | ---------------------------------------- | ----------------------- | ---------------------------------- | ---------------------------------------------------------------- |
| `tls`   | `legacy.example.com` |                                          | proxy                   | `10.0.0.5:443`                     | layer4 listener wrapper, before TLS termination; TLS passthrough |
| `https` | `app.example.com`    | path `/api/*`                            | reverse proxy           | `10.0.0.11:8080`, `10.0.0.12:8080` | strip prefix `/api`; load balancing `least_conn`                 |
| `https` | `app.example.com`    | *otherwise*                              | reverse proxy           | `localhost:3000`                   |                                                                  |
| `https` | `admin.example.com`  | remote_ip `192.168.0.0/16`, `10.0.0.0/8` | reverse proxy           | `https://10.0.0.20:8443`           | basic auth                                                       |
| `https` | `admin.example.com`  | *otherwise*                              | respond 403 `Forbidden` |                                    |                                                                  |

`tests/data/example.json` is a complete sample configuration.

## SVG diagram

`--svg FILE` writes the overview as an SVG picture. The markdown then links to that file in place of the mermaid diagram. `--svg -` prints only the SVG.

```sh
curl localhost:2019/config/ | caddyviz -o out.md --svg out.svg
curl localhost:2019/config/ | caddyviz --svg - > out.svg
```

- Requests are rows on the left, one card for each Caddy server. Upstreams are on the right, one card for each machine.
- A curve joins each proxied request to its upstream. The curve has the color of the machine it goes to.
- A request that Caddy answers itself ends in a dashed chip in its own row, for example `respond 403: Forbidden`.
- `caddyviz` computes every position itself, so the layout is the same in every viewer. The upstream cards follow the order of the requests that reach them, which keeps the curves from crossing more than they must.
- The picture follows the light or dark color scheme of the viewer.

## What is read

- The `http` app: routes, matchers, `subroute`, named routes, `reverse_proxy`, and the handlers that answer a request themselves (`static_response`, `file_server`, `error`).
- caddy-l4: the `layer4` app, and the `layer4` listener wrapper of an HTTP server.
- `http` or `https` follows Caddy's automatic HTTPS rules.
- Authentication, `forward_auth` and rewrites appear in the Notes column. Handlers that do not change the destination (`encode`, `headers`, ...) are left out. An unknown handler is shown by its name.
- Secrets such as password hashes are never written to the output.

## Development

```sh
uv run pytest
uv run ruff check
uv run ty check
```
