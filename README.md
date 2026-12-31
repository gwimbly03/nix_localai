# local-ai

NixOS and Home Manager modules for llama.cpp, Qwen image and GIF tools,
OpenCode and a read-only performance dashboard. Targets x86-64 Linux
with NVIDIA CUDA. The host supplies the NVIDIA driver, user account,
unfree package policy and network access rules.

See the [Megatronus access and setup guide](runtime/README.md) for host-specific details.

## Setup

Add the input to your flake and pass inputs to both module systems.

```nix
inputs.local-ai = {
  url = "github:gwimbly03/nix_localai";
  inputs.nixpkgs.follows = "nixpkgs";
};
```

In the NixOS host module use

```nix
imports = [ inputs.local-ai.nixosModules.default ];
services.localAI = {
  enable = true;
  user = "alice";
  presetsDir = "/home/alice/Documents/local-ai/runtime";
};
```

In the Home Manager module for that user use

```nix
imports = [ inputs.local-ai.homeManagerModules.default ];
programs.localAI = {
  enable = true;
  configDir = "/home/alice/Documents/local-ai/runtime";
};
```

Clone this repository into `~/Documents/local-ai` before activating the host.
Home Manager links `runtime/AGENTS.md` and `runtime/models.ini` outside the
Nix store. The inference service mounts `runtime/` read-only. Keep credentials
out of this directory. The checkout must remain available after activation.

Edit the linked files without rebuilding. Start a fresh OpenCode session for
instruction changes and reload the idle router for preset changes. The default
flake package exports the same presets. Keep model weights in `~/Models`.
For another checkout location, set both directory options to its runtime folder.

## Services

Use http://127.0.0.1:8080/ for chat, /images/ for media and /metrics/ for
performance. /metrics/data returns aggregate counters. llama.cpp listens
on 127.0.0.1:5030. OpenCode uses its OpenAI-compatible API. TinyFish
receives web search terms. Each client manages its own conversations.
The media worker returns output only to the caller and unloads text
inference before GPU image generation.

Set services.localAI.steamUnload for Steam game launches. Set tailnetHost
only for a trusted host you configure separately. The host controls
firewall rules, remote access and OpenCode browser routing.

Run `nix flake check --no-build` and test host changes with
`--override-input local-ai "git+file://$PWD" --no-write-lock-file` from this
checkout. The chat UI patches depend on llama.cpp in the host's nixpkgs.
Keep config/qwen-profiles.nix IDs consistent with editable profiles.
Image model revisions and SHA-256 hashes are in `src/image-models.json`.

## Temporary OpenCode links

Enable `programs.localAI.sharing.enable = true;` alongside
`programs.localAI.enable` in Home Manager. The user must be able to run
Tailscale Funnel on HTTPS port 10000. Keep that port dedicated to this
viewer. No port is opened by installing the package.

In OpenCode Build mode, use these commands with shell tools enabled.

| Command | Action |
| --- | --- |
| `/share` | Immediately publish a 24-hour read-only snapshot |
| `/share 30m` or `/share 1h` | Choose a lifetime between one minute and one day |
| `/share live` or `/share live 1h` | Immediately publish with automatic updates |
| `/share preview` or `/share preview live` | Review the selection privately before publishing |
| `/update <id>` | Replace this chat's selection at the same URL and original expiry |
| `/shares` | List active IDs, modes, UTC expiry times and this conversation’s public links |
| `/unshare` | Revoke all links for the current conversation |
| `/unshare <id>` | Revoke one link by its 12-character ID |

The agent runs `opencode-share share [live] [duration]` in the current shell
using OPENCODE_SESSION_ID. It returns a public Tailscale Funnel URL, ID
and expiry. Anyone with the link can read and copy the conversation
without joining your tailnet. The hostname is visible in the URL.

Direct sharing includes every eligible user message and final reply.
Use `/share preview` before sharing sensitive chats. Open the ten-minute
local review URL to choose messages and add a public title. Only this
optional workflow and edits require approval in the browser.

### Updating an existing link

Run `/shares` and copy the 12-character ID. In the original conversation,
run `/update <id>` and open the local review page. Select the messages to
show. Older links without selection history start with all messages unchecked.
Confirming replaces the page at the same address. Static viewers should
reload the page to see the changes.

Check **Include future messages automatically** to switch to live mode.
Leave it unchecked to freeze the approved selection, including when editing
a live link. Closing the preview without submitting makes no changes.

**Live links publish future prompts and final replies without further review.**
Only use them for a conversation you intend to keep sharing. The viewer
polls OpenCode every 10 seconds and live pages refresh every 12 seconds.
An unavailable session, reordered history or an oversized export can
leave the last page in place. Use `/update` to review the latest selection
or `/unshare` to revoke. Unchecked history stays hidden. Live mode stores
the session ID locally in the private runtime directory for polling.

The viewer serves text and Markdown. It excludes attachments, separate
reasoning parts and tool records. Automatic masking is best effort. Review
every message for private details, including URLs and code. A program
running as your Linux user can also access the local preview and files.
The public listener only accepts reads at a random path. No publisher,
OpenCode API or chat directory is exposed by it.

The helper stores drafts and snapshots in the user's runtime directory.
The PC, user service and network must stay online. Revocation blocks new
reads but cannot erase copies. To revoke from a terminal use
`opencode-share list` and `opencode-share revoke <id>`. The foreground
Funnel stops when the last link expires or is revoked.

## Rust helpers

Build with `nix build .#local-ai`. The build runs the Rust tests. The NixOS and
Home Manager modules select the packaged binaries automatically.

- `qwen` streams chat completions from llama.cpp.
- `metrics` serves aggregate counters on loopback port 5033.
- `qwen-image-tool` handles the media MCP protocol. Only the llama.cpp
  configuration exposes `tinyfish_web_search` through a separate `tinyfish` MCP entry.
- `opencode-share` runs the temporary viewer, verifies session ownership,
  filters OpenCode exports, masks secrets and renders Markdown. Its Nix
  wrapper supplies systemd, Tailscale and OpenCode.
- `qwen-image` serves the image editor, manages CUDA jobs and encodes
  animated GIFs. FFmpeg handles video clips.
- `qwen-reference` runs separately and downloads browser-selected images
  with curl using a checked, pinned destination address.

All custom services run as Rust binaries. Model inference stays in the CUDA
backends. The first share or preview after an upgrade starts the new viewer
on demand. Existing links retain their tokens and original expiry times.

Run `nix flake check` for sandboxed integration tests. The sharing test uses
synthetic messages and mock commands. The media test exercises the local
HTTP endpoints, MCP, title animation and video conversion without a GPU.

## Illustration presets

In llama.cpp or OpenCode, ask to generate an image with the Anime, Manga
or Anime wallpaper preset. The same styles appear in the local image
editor under Style. The optional `generate_image` argument `style` takes
`anime`, `manga` or `anime_wallpaper`. Wallpaper defaults to 1344×768.
An explicit size wins. Default leaves the prompt unchanged. All presets
use the installed Qwen image weights.

## Shared instructions

Edit the marked shared section of `runtime/AGENTS.md` for all chat models.
OpenCode reads the linked file. Rebuild the flake and refresh the browser
to update llama.cpp chat and the packaged terminal clients. Keep private
paths, host details and app-specific commands outside the shared section.
The browser bundle contains the shared text. Chats and tool permissions
remain separate. Direct API clients supply their own instructions.

## Chat models and updates

Choose Qwen4 35B, Muse Glimmer 1.5 30B or NemoChonk Nano 95B A7B Preview
in OpenCode or the llama.cpp UI. The commands `qwen`, `muse` and `nemo` accept `--profile fast`,
`--profile balanced` (default) or `--profile deep`. All three modes for
each family share the same cached weights. Qwen Balanced remains the
OpenCode default.

NemoChonk uses Unsloth UD-Q4_K_XL in two cached files (53.38 GB total).
The text profiles use a 16,384-token context and low, high or maximum
reasoning effort. Try `nemo --profile fast "Explain this error"`. Allow
room in system RAM for weights that do not fit in VRAM.

All Muse and Qwen chat profiles support image uploads in llama.cpp and OpenCode.
Muse uses AtomicChat Q4_K_M with its matching vision projector.
Fast uses low effort, zero budget and a bias
against the model-specific private channel token. Verify that token before
switching tokenizers. Fast can skip tool calls. Prefer Balanced (medium
effort, requested 2,048-token reasoning budget) or Deep (xhigh effort,
no separate thinking cap) for agent work. Budget enforcement depends on
the model template. The context and output limits still apply.

Run `ai-model-updates` to compare the configured Hugging Face GGUF cache
and image pins against published file hashes. Home Manager schedules
`ai-model-updates.timer` daily and shortly after login. It uses desktop
notifications for changed or removed files and remembers previous alerts
under `$XDG_STATE_HOME/local-ai`. The check sends public repository IDs to
Hugging Face. It never uploads chats, downloads weights or changes pins.
It skips local-only models, uncached repositories and new model families.
Inspect failures with `journalctl --user -u ai-model-updates`.
