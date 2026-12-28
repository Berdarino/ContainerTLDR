# ContainerTLDR

Tells you when a container you run has a newer image, and what actually changed upstream: breaking changes,
security fixes and highlights, summarised by an LLM from the release notes.

Diun, What's Up Docker and Watchtower tell you *that* an image changed. You still have to open a few GitHub
release pages to decide whether it's safe to update. ContainerTLDR reads them for you and sends one notification
per update:

```
⬆️ radarr: 6.1.1.10360 → 6.4.4.10685
Breaking / action needed: None mentioned
Security: None mentioned
Highlights:
- Improved handling of qBittorrent authentication and compatibility with newer versions.
- Added support for RQBit download client.
- Enhanced logging and error handling for various operations.
- Fixed issues with parsing and importing items from download clients.
- Improved reliability and performance in managing media files and database operations.
Verdict: Safe to update - No breaking changes or security issues mentioned, with several performance and
compatibility improvements.
Stack: arr · Image: lscr.io/linuxserver/radarr:latest
Summarised by qwen3:8b from 3 release notes
```

That summary is real qwen3:8b output for Radarr's 6.2.1, 6.3.0 and 6.4.4 releases. On Discord it arrives as an
embed whose title links to the release notes; other services get the same text.

Images rebuilt with the same app version, like LinuxServer's weekly base image updates, aren't summarised. They're
listed together in one short message.

ContainerTLDR never updates or restarts anything. It only tells you.

An optional [web UI](#web-ui) keeps the summaries of the updates you haven't deployed yet:

![The status page: the last check, and a Radarr update waiting to be deployed, with its summary](docs/status.png)

## How it works

1. On a schedule (04:30 by default) it lists your running containers through the Docker API. The
   [web UI](#web-ui) has a button to check right away, and a [webhook](#webhooks) from Diun, What's Up Docker or
   Dockhand can ask for a check of one image.
2. For each image it asks the registry for the tag's current digest. That's a HEAD request, which doesn't count
   against Docker Hub's pull limit.
3. When the digest has changed, it reads the app version from the running image and the new one (the
   `org.opencontainers.image.version` label or an environment variable), finds the upstream repo on GitHub, GitLab
   or Codeberg, and collects every release note in between. If the releases say next to nothing, it reads the
   project's changelog instead.
4. An LLM summarises them, and the summary goes to Discord or any of the services
   [Apprise](https://github.com/caronc/apprise) supports (ntfy, Telegram, Gotify, Slack, email and many more).
5. It remembers what it reported, so each update is reported once. A weekly rebuild of an update you've already
   been told about stays quiet. Problems are reported once too, and again only if they clear up and come back.

Notes that are too long for the model are shortened, but their breaking changes and security fixes are kept in. An
update whose notes were shortened never gets "Safe to update", because the model didn't see all of them.

## Quick start

Copy [examples/docker-compose.yml](examples/docker-compose.yml), fill in your notification URL and where your
Ollama runs, then:

```sh
docker compose up -d
```

The example runs ContainerTLDR behind a read-only Docker socket proxy, with a read-only root filesystem.

The first run records what's already pending without sending anything, so installing it doesn't set off a burst of
messages. To see a notification straight away, post a test summary for one of your containers:

```sh
docker compose exec containertldr containertldr --test radarr
```

That summarises the last few releases of the container's app and posts the result with a `[TEST]` prefix. To see
what a normal check would send, without sending or saving anything:

```sh
docker compose run --rm containertldr --once --dry-run
```

## Configuration

Everything can be set with environment variables. With a [web UI](#web-ui) password, most of it can be changed on
the settings page too, but an environment variable always wins.

| Variable | Default | |
|---|---|---|
| `CTLDR_NOTIFY_URLS` | required | Apprise URLs, separated by commas or newlines. Discord webhooks (`discord://id/token` or `https://discord.com/api/webhooks/...`) get rich embeds |
| `CTLDR_SCHEDULE` | `30 4 * * *` | When to check, as a cron expression |
| `CTLDR_TZ` or `TZ` | `UTC` | Timezone for the schedule |
| `CTLDR_DOCKER_HOST` | `unix:///var/run/docker.sock` | Or `tcp://socket-proxy:2375` |
| `CTLDR_LLM_PROVIDER` | `ollama` | `ollama`, `openai_compat` (LM Studio, vLLM, llama.cpp, LocalAI and others) or `none`, which sends the first lines of each release instead of a summary |
| `CTLDR_LLM_URL` | `http://ollama:11434` | For `openai_compat`, the base URL including `/v1` |
| `CTLDR_LLM_MODEL` | `qwen3:8b` | |
| `CTLDR_LLM_API_KEY` | | For hosted OpenAI-compatible APIs |
| `CTLDR_LLM_NUM_CTX` | `8192` | Ollama's context size |
| `CTLDR_NOTES_MAX_CHARS` | `18000` | How much release-note text goes to the model at most |
| `GITHUB_TOKEN` | | Raises GitHub's limit from 60 to 5000 requests an hour. It needs no scopes |
| `CTLDR_INITIAL_RUN` | `baseline` | What the first run does with updates that are already pending: `baseline` (record them quietly) or `notify` |
| `CTLDR_NOTIFY_REBUILDS` | `true` | Send the grouped "rebuilt images" message |
| `CTLDR_INCLUDE_LABEL` | | Only check containers with this label (`key` or `key=value`) |
| `CTLDR_EXCLUDE_LABEL` | | Never check containers with this label |
| `CTLDR_INSECURE_REGISTRIES` | | Registries to reach over plain http, comma-separated |
| `CTLDR_DATA_DIR` | `/data` | Where it keeps what it has reported |
| `CTLDR_LOG_LEVEL` | `info` | `debug`, `info`, `warning` or `error` |
| `CTLDR_WEB_PORT` | | Turns on the [web UI](#web-ui) on this port. Without it, nothing listens |
| `CTLDR_WEB_HOST` | `0.0.0.0` | The address the web UI listens on |
| `CTLDR_WEB_PASSWORD` | | Every web UI page asks for it, and the settings page is only there with it |
| `CTLDR_WEBHOOK_TOKEN` | | Turns on the [webhooks](#webhooks), which need it to ask for a check |

`CTLDR_NOTIFY_URLS`, `CTLDR_LLM_API_KEY`, `GITHUB_TOKEN`, `CTLDR_WEB_PASSWORD` and `CTLDR_WEBHOOK_TOKEN` also work
with a `_FILE` suffix pointing at a file, for Docker secrets.

## Container labels

Most images need nothing. When ContainerTLDR picks the wrong repo or can't find an image's version, label the
container:

| Label | |
|---|---|
| `containertldr.enable=false` | Skip this container |
| `containertldr.repo` | The repo with the release notes: `owner/name` on GitHub, or the address of a GitLab, Codeberg, Forgejo or Gitea repo, like `https://codeberg.org/owner/name` |
| `containertldr.version` | Where the image keeps its app version: `label` (`org.opencontainers.image.version`, the default), `env:NAME`, or `none` to go by the images' build dates |
| `containertldr.tag-prefix` | Only count release tags starting with this, for repos that release several things |
| `containertldr.changelog` | Read the release notes from this address instead: a text or Markdown file, a web page or an RSS feed, with a heading per version. For a page per version, put `{version}` in it; the page above has to link to them |
| `containertldr.notes-url` | Link to send when no release notes are found |
| `containertldr.commits=true` | The image is built from a branch: summarise the commits between the two builds |
| `containertldr.newer-tags=true` | Also report [newer versions under another tag](#newer-tags) |

For example, an app from a repo that also releases other packages, with its version in an environment variable:

```yaml
services:
  app:
    image: ghcr.io/example/app:latest
    labels:
      containertldr.version: env:APP_VERSION
      containertldr.tag-prefix: "@example/app@"
```

The [web UI](#web-ui) can set the same fields for an image, for every container that runs it, without touching
the compose file. A label still wins over that.

A self-hosted repo counts as GitLab when its host starts with `gitlab.`, and as Forgejo or Gitea otherwise. Labels
that are built into an image work too, except that they can't name a changelog or a host other than GitHub: images
come from anyone, and that address could be on your own network.

Without a label, the repo comes from a fix made in the web UI, then from a short list of built-in defaults for
popular images whose own labels point at the wrong place (LinuxServer's, for example), then from the image's
`org.opencontainers.image.source` label, then from its `ghcr.io/owner/name` path. When the repo was guessed, the
notification says so, and the web UI highlights it.

## Newer tags

Normally only the tag you run is checked: running `postgres:18`, you hear about 18.7 but not about 19. To hear about
those as well, label the container:

```yaml
services:
  db:
    image: postgres:18
    labels:
      containertldr.newer-tags: true
```

The notification then names the tag, like `postgres: 18.7 → 19.0 (new tag 19)`, and summarises everything in between.
To update, change the tag in your compose file.

- Only the newest tag is reported, once, and only if it's written the same way: `8.2-alpine` goes to `8.4-alpine`, not
  to `8.4` or `8.4.1-alpine`. Pre-releases only count if you run one. Tags like `latest` have nothing newer.
- It's off by default, so that pinned tags don't set off a burst of messages.
- Updates of the tag you run are still reported on their own.

## Web UI

Set `CTLDR_WEB_PORT` and publish that port (see the commented lines in the example compose file) for a small web
UI:

- Status: when the last check ran, what it found and its errors, when the next one is due, and the updates that
  were reported but aren't deployed yet, with their summaries. "Check now" runs the same check as the schedule
  without waiting for it, and what it finds is sent as usual. The button is only there with `CTLDR_WEB_PASSWORD`.
- History: the updates you've deployed since, with their summaries, for when something broke after one. The last 100
  are kept.
- Containers: how the next check will read each running image: where its release notes come from and how that was
  found, its version, and the `containertldr.*` labels in effect. Rows where the repo was guessed, or where no
  repo or version was found, are highlighted. Those probably need a label or a fix.
- An image's page: fix how it's read (the same fields as the labels, with what ContainerTLDR would do otherwise
  shown greyed out), and send a `[TEST]` summary for one of its containers to check the fix. Only with
  `CTLDR_WEB_PASSWORD`.
- Settings: the settings from the table above, to change and save, and buttons that test notifications, the LLM,
  Docker and the GitHub token. Only with `CTLDR_WEB_PASSWORD`.

![The containers page: each image with where its release notes come from and its version; a guessed repo is
highlighted](docs/containers.png)

Without `CTLDR_WEB_PASSWORD`, the status and containers pages are open to anyone who can reach the port, so keep it
on your LAN, or put it behind your reverse proxy's authentication if it's reachable from further away. With a
password, every page asks for it.

On the settings page, a setting that an environment variable sets (plain `TZ` included) is shown but can't be
changed, so a compose file in git keeps working as it is. An empty field means the default. Secrets can be replaced
or cleared but are never shown. Saved settings and fixes are kept in `/data/settings.json` and apply from the next
check, without a restart. The test buttons use what's saved.

The pages only read the Docker API and what the checks saved, so opening them costs no registry or GitHub rate
limit.

For an uptime monitor, `/health` answers `ok` while the scheduled check is on time and 503 when it's overdue. It
needs no login and says nothing else.

## Webhooks

If you already run Diun, What's Up Docker or Dockhand, let it tell ContainerTLDR about an update as soon as it
sees one. It keeps doing the detecting, and the summary follows right away instead of at the next scheduled check.

Set `CTLDR_WEBHOOK_TOKEN` to a long random string, and `CTLDR_WEB_PORT`, since the webhooks share the web UI's
port. Then point the other tool at ContainerTLDR (here `containertldr:8080`, on the same Docker network):

| Sender | URL | Token |
|---|---|---|
| Diun | `http://containertldr:8080/hooks/diun` | `Authorization: Bearer <token>` header |
| What's Up Docker | `http://containertldr:8080/hooks/wud` | Bearer auth |
| Dockhand | `json://containertldr:<token>@containertldr:8080/hooks/dockhand` | in the URL |
| Anything else | `http://containertldr:8080/hooks/generic`, posting `{"image": "redis:8"}` | `Authorization: Bearer <token>`, or `?token=<token>` |

Diun's webhook notification needs `method: POST`, since its default is GET:

```yaml
notif:
  webhook:
    endpoint: http://containertldr:8080/hooks/diun
    method: POST
    headers:
      authorization: Bearer <token>
```

What's Up Docker's HTTP trigger:

```yaml
WUD_TRIGGER_HTTP_CONTAINERTLDR_URL: http://containertldr:8080/hooks/wud
WUD_TRIGGER_HTTP_CONTAINERTLDR_AUTH_TYPE: BEARER
WUD_TRIGGER_HTTP_CONTAINERTLDR_AUTH_BEARER: <token>
```

In Dockhand, add an Apprise channel with the URL above (`jsons://` for https) and link it to the environment's
"updates detected" event. Other events are accepted but checked for nothing.

- A webhook is answered at once. The check, and the summary, follow one image at a time, and never alongside a
  scheduled check.
- It's an ordinary check of that image, so an update is still reported only once, whichever noticed it first.
- When What's Up Docker reports a newer tag, that tag is summarised, with or without the
  [`newer-tags`](#newer-tags) label. From the others, a notice about a tag you don't run finds nothing new.
- Webhooks don't use the web UI's login, only the token. Prefer a header to `?token=`, since a URL can end up in a
  reverse proxy's log.

## Models

Summaries run one at a time. On a GTX 1080, qwen3:8b with an 8k context takes 20 to 50 seconds per summary.
Checks run at night, so slower hardware is fine too; it just takes longer.

Any OpenAI-compatible endpoint works with `CTLDR_LLM_PROVIDER=openai_compat`. With `none`, no model is needed.
If the model can't be reached, the update is still reported, marked "summary unavailable".

## Private registries

Mount your `~/.docker/config.json` at `/config/config.json`. Logins kept by a credential helper (`credsStore` in
that file) aren't supported yet.

## Without the socket proxy

You can mount `/var/run/docker.sock` directly and leave `CTLDR_DOCKER_HOST` at its default. The container runs
as uid 1000, so it also needs the socket's group: add `group_add: ["<gid>"]` to the service, where `<gid>` comes
from `stat -c %g /var/run/docker.sock`. The proxy is the safer choice, because ContainerTLDR then can't do anything
but read.

## Security

ContainerTLDR only reads from Docker, listens on no port unless you turn on the [web UI](#web-ui), and never logs
secrets. Release notes are treated as untrusted text: the model has no tools, can't ping anyone, and its verdict is
checked against the breaking changes it lists. See [SECURITY.md](SECURITY.md) for the details and how to report a
problem.

## Limitations

- Release notes come from GitHub, GitLab, Codeberg and other Forgejo or Gitea servers, or from a changelog. Private
  repos outside GitHub aren't supported.
- Only the tag you run is checked, unless you ask for [newer tags](#newer-tags).
- Registry logins from credential helpers aren't supported.
- A summary is only as good as the release notes and the model. For updates that matter, read the notes too.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
