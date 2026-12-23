# Protocolis for Hermes

A Hermes plugin that lets the agent use websites through the [Protocolis engine](https://github.com/protocolis-labs/engine).

Protocolis turns a live page into named operations (`fill`, `clickPhrase`, `refine`, `extract`, ...) on first contact, with no script written per site, and reads the page back after each one. A reply says what changed, or why nothing did, so the agent does not report a click as done when the page did not move.

## What you get

- One tool, `protocolis`. The model passes a list of operations; the engine runs them in one browser session and returns its reply.
- One skill, `protocolis:browse`: the engine's full operation card.

## Install

Use Node.js 24 or later with npm. In an interactive terminal, run

```bash
hermes plugins install protocolis-labs/hermes-plugin --enable
```

Approve **Install Node dependencies** when Hermes asks. Hermes installs the [locked engine](package.json) inside the plugin. No global npm install is needed.

For the default Hermes profile, finish setup once in your terminal. Review the license and terms and decide whether to accept them. If you decline, setup stops.

```bash
cd ~/.hermes/plugins/protocolis
npm run setup
```

For another profile, use its plugin directory. If your installer skipped Node dependencies (including a non-interactive or Desktop install), run `npm ci` there before `npm run setup`. Restart the Hermes session after enabling the plugin.

Already use a global `apc` (1.0.16 or later)? You can decline the Node dependencies prompt and keep using it. Run `apc --accept-terms` and `apc setup` if needed. A plugin-local install takes priority and stays at its locked version until updated with the plugin.

To make it the agent's only browser, turn the stock browser tools off in `config.yaml`:

```yaml
agent:
  disabled_toolsets: [browser, web]
```

## What it does on your machine

- **Runs a local program.** Each tool call runs the plugin-local engine through Node.js or falls back to `apc` on PATH if the local engine is absent. Operations are JSON arguments passed without a shell. The plugin itself makes no network request.
- **Limits the child environment.** The plugin forwards only the runtime, directory and display settings listed in `_CLI_ENV` in [the plugin source](__init__.py). Hermes provider keys, approval flags and broker passphrases stay out of the child environment.
- **The engine browses the web.** `apc` drives a local Chrome and keeps a background process alive between calls so a session stays on its page. The [engine](https://github.com/protocolis-labs/engine#install) downloads its pinned browsers (about 850 MB) and default models (about 1.3 GB). Model downloads can start during npm installation, setup or first use.
- **Sign-ins go through the engine's local password broker.** The plugin never sees, stores or passes a password, and the model is never given one.
- **Stays on the public internet.** Addresses in operations go through Hermes' URL safety check, and `file:` is refused, also inside `view-source:` or `jar:`. The plugin then starts the engine with `APC_DESTINATIONS_PUBLIC_ONLY=1`: the engine connects its browser only to public addresses, so a redirect, a page script, a frame or a WebSocket cannot reach your local network or a cloud metadata service. WebRTC calls do not use that path and are not covered. Sessions opened by the plugin have names starting with `hermes-public-`, so it never joins one you opened yourself. The engine's separate account browsers are not available through the plugin.
- **Sends only files you set aside.** Uploads are off until you set `PROTOCOLIS_UPLOAD_ROOT` to an absolute folder (not your home folder). Every file must be inside it after links are resolved, and must pass Hermes' sensitive-file check. The engine is given the real path that was checked. Files the engine saves go only to your Downloads folder, the temporary folder or that folder, and through Hermes' write check.
- **Fails closed.** If Hermes' checks cannot be loaded, the plugin opens, sends and saves nothing.
- **Page scripts.** The engine has an `eval` operation as a bounded fallback for what no checked operation covers. Its effect is reported as unchecked.
- **No telemetry**, no stored credentials and no installation or license acceptance by tool calls.

## Licence

The plugin's code is MIT. Two things are not: the operation card in `skills/browse/SKILL.md`, which is part of the Protocolis engine and stays under the Business Source License 1.1 (see [NOTICE](NOTICE)), and the engine the plugin calls, a separate program under BUSL 1.1 (source-available); see its [licence](https://github.com/protocolis-labs/engine/blob/main/LICENSE).

## Measured with Hermes

Upstream Hermes, the same model and the same tasks, with its stock browser tool and with Protocolis: recordings and figures are at https://protocolis.co/hermes/. Those runs gave Hermes the engine through its terminal tool; this plugin passes the same operations through a tool of its own.
