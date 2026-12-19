# Protocolis for Hermes

A Hermes plugin that lets the agent use websites through the [Protocolis engine](https://github.com/protocolis-labs/engine).

Protocolis turns a live page into named operations (`fill`, `clickPhrase`, `refine`, `extract`, ...) on first contact, with no script written per site, and reads the page back after each one. A reply says what changed, or why nothing did, so the agent does not report a click as done when the page did not move.

## What you get

- One tool, `protocolis`. The model passes a list of operations; the engine runs them in one browser session and returns its reply.
- One skill, `protocolis:browse`: the engine's full operation card.

## Install

1. Install the engine yourself, version 1.0.8 or later (Node.js 24 or later). The plugin does not install it:

   ```bash
   npm install -g @protocolis/engine
   apc --accept-terms   # read and accept the engine's licence and terms
   apc setup            # downloads the engine's pinned browser
   ```

2. Install and enable the plugin:

   ```bash
   hermes plugins install protocolis-labs/hermes-plugin
   hermes plugins enable protocolis
   ```

To make it the agent's only browser, turn the stock browser tools off in `config.yaml`:

```yaml
agent:
  disabled_toolsets: [browser, web]
```

## What it does on your machine

- **Runs a local program.** Each tool call starts `apc --session LABEL '<json>' ...` with a fixed argument list (no shell line). The plugin itself makes no network request.
- **Limits the child environment.** The plugin forwards only the runtime, directory and display settings listed in `_CLI_ENV` in [the plugin source](__init__.py). Hermes provider keys, approval flags and broker passphrases stay out of the child environment.
- **The engine browses the web.** `apc` drives a local Chrome and keeps a background process alive between calls so a session stays on its page. On first use the engine downloads its browser and its bundled models; that is the engine's own setup, pinned by its release.
- **Sign-ins go through the engine's local password broker.** The plugin never sees, stores or passes a password, and the model is never given one.
- **Page scripts.** The engine has an `eval` operation as a bounded fallback for what no checked operation covers. Its effect is reported as unchecked.
- **No telemetry**, no stored credentials and no files written by the plugin.

## Licence

The plugin's code is MIT. Two things are not: the operation card in `skills/browse/SKILL.md`, which is part of the Protocolis engine and stays under the Business Source License 1.1 (see [NOTICE](NOTICE)), and the engine the plugin calls, a separate program under BUSL 1.1 (source-available); see its [licence](https://github.com/protocolis-labs/engine/blob/main/LICENSE).

## Measured with Hermes

Upstream Hermes, the same model and the same tasks, with its stock browser tool and with Protocolis: recordings and figures are at https://protocolis.co/hermes/. Those runs gave Hermes the engine through its terminal tool; this plugin passes the same operations through a tool of its own.
