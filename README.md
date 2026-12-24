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

Already use a global `apc` (1.0.21 or later)? You can decline the Node dependencies prompt and keep using it. Run `apc --accept-terms` and `apc setup` if needed. A plugin-local install takes priority and stays at its locked version until updated with the plugin.

To make it the agent's only browser, turn the stock browser tools off in `config.yaml`:

```yaml
agent:
  disabled_toolsets: [browser, web]
```

## What it does on your machine

- **Runs a local program.** Each tool call runs the plugin-local engine through Node.js or falls back to `apc` on PATH if the local engine is absent. Operations are JSON arguments passed without a shell. The plugin resolves the host names in addresses for Hermes' URL safety check and makes no other network request.
- **Limits the child environment.** The plugin forwards only the runtime, directory and display settings listed in `_CLI_ENV` in [the plugin source](__init__.py). Hermes provider keys, approval flags and broker passphrases stay out of the child environment.
- **The engine browses the web.** `apc` drives a local Chrome and keeps a background process alive between calls so a session stays on its page. The [engine](https://github.com/protocolis-labs/engine#install) downloads its pinned browsers (about 850 MB) and default models (about 1.3 GB): a solver for verification challenges and a document reader. Model downloads can start during npm installation, setup or first use.
- **No outside lookups about the sites you visit.** On its own, the engine asks public DNS services, Cert Spotter and Common Crawl about a public site to find its useful pages. The plugin starts it with that turned off (`APC_ENTRY_HINTS_OUTSIDE_LOOKUPS=off`).
- **Verification challenges.** By default, the engine tries to solve some CAPTCHAs with local models and makes its browser look less like an automated one. You can turn either off in the engine's settings.
- **Sign-ins go through the engine's local password broker.** The plugin never sees, stores or passes a password, and the model is never given one.
- **Asks you before a saved card is used.** If you keep cards in the engine's local broker, the plugin starts the engine so that it holds every fill from a saved card (`APC_CARD_APPROVAL=host`), whatever the engine's own payment setting says. When the agent goes to use one, Hermes shows its own approval prompt with the site and the card's title (digits covered). Nothing from the card is filled until you say yes. No, no answer, or nobody there to ask: nothing is filled. Every purchase asks again, also after a "session" or "always" answer. If Hermes runs with approvals off or YOLO on, it asks nobody, and the card is not used. Through this plugin's tool the model cannot give the approval itself: the plugin refuses an approval the model writes, and the engine releases a held card only for a proof made from a random secret the plugin keeps, one per user (`~/.local/state/protocolis-hermes/.env` on Linux, `Library/Application Support/protocolis-hermes` on macOS, `%LOCALAPPDATA%\protocolis-hermes` on Windows). Hermes' own file tools refuse to read a file of that name. **An agent that also has a terminal on this machine is not stopped by any of this**: it runs as you, so it can read that file, or run the engine directly without the plugin, where the engine's own payment setting applies (by default the agent pays without asking). There, Hermes' approval of terminal commands is what stands in the way. If you have set the engine itself to ask for your PIN before payments, that stays: the PIN is asked in the engine's Relay, not in the chat. The engine lets an agent read a card's holder name, expiry and billing address, so the agent can type those itself; the number and the security code are never readable and go in only this way. A browser session under one of the plugin's names that was not started this way is closed and started again before anything runs in it.
- **Stays on the public internet.** Addresses in operations go through Hermes' URL safety check, and `file:` is refused, also inside `view-source:` or `jar:`. The plugin then starts the engine with `APC_DESTINATIONS_PUBLIC_ONLY=1`: the engine connects its browser only to public addresses, so a redirect, a page script, a frame or a WebSocket cannot reach your local network or a cloud metadata service. WebRTC calls do not use that path and are not covered. Sessions opened by the plugin have names starting with `hermes-public-`, so it never joins one you opened yourself. The engine's separate account browsers are not available through the plugin.
- **Sends only files you set aside.** Uploads are off until you set `PROTOCOLIS_UPLOAD_ROOT` to an absolute folder (not your home folder). Every file must be inside it after links are resolved, and must pass Hermes' sensitive-file check. The engine is given the real path that was checked. Files the engine saves go only to your Downloads folder, the temporary folder or that folder, and through Hermes' write check.
- **Fails closed.** If Hermes' checks cannot be loaded, the plugin opens, sends and saves nothing.
- **Page scripts.** The engine has an `eval` operation as a bounded fallback for what no checked operation covers. Its effect is reported as unchecked.
- **Keeps a history you can read.** The engine records the pages the agent opened, what it clicked, filled in, uploaded or downloaded, its sign-ins, and what came of each, under the name Hermes. Typed values, passwords and card numbers are not in it. It stays on your computer for a year unless you change that; see it with `npx apc history` in the plugin directory (or `apc history`), or in the engine's app, where you can also turn it off.
- **No telemetry**, no stored credentials (the one file the plugin keeps is the secret named above) and no installation or license acceptance by tool calls.

## Licence

The plugin's code is MIT. Two things are not: the operation card in `skills/browse/SKILL.md`, which is part of the Protocolis engine and stays under the Business Source License 1.1 (see [NOTICE](NOTICE)), and the engine the plugin calls, a separate program under BUSL 1.1 (source-available); see its [licence](https://github.com/protocolis-labs/engine/blob/main/LICENSE).

## Measured with Hermes

Upstream Hermes, the same model and the same tasks, with its stock browser tool and with Protocolis: recordings and figures are at https://protocolis.co/hermes/. Those runs gave Hermes the engine through its terminal tool; this plugin passes the same operations through a tool of its own.
