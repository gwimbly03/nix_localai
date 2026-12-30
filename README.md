# local-ai

NixOS and Home Manager modules for llama.cpp, Qwen image and GIF tools,
OpenCode and a read-only performance dashboard. Targets x86-64 Linux
with NVIDIA CUDA. The host supplies the NVIDIA driver, user account,
unfree package policy and network access rules.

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
  presetsDir = "/home/alice/ai-config";
};
```

In the Home Manager module for that user use

```nix
imports = [ inputs.local-ai.homeManagerModules.default ];
programs.localAI = {
  enable = true;
  configDir = "/home/alice/ai-config";
};
```

Create that directory with editable AGENTS.md and models.ini. Home Manager
links them outside the store. Keep secrets out of the directory because
the inference service mounts it read-only. Omit configDir to manage the
files yourself. The default presets path is ~/.config/llama.cpp and
the default models directory is ~/Models. Run
`nix build --no-link --print-out-paths` here for the starter presets.
Copy the resulting file to a writable models.ini or merge existing presets.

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
Image model revisions are in modules/nixos/qwen-image.nix.

## Temporary OpenCode links

Enable `programs.localAI.sharing.enable = true;` alongside
`programs.localAI.enable` in Home Manager. The user must be able to run
Tailscale Funnel on HTTPS port 10000. Keep that port dedicated to this
viewer. No port is opened by installing the package.

In OpenCode Build mode, use these commands with shell tools enabled.

| Command | Action |
| --- | --- |
| `/share` | Prepare a private preview for a 24-hour snapshot |
| `/share 30m` or `/share 1h` | Choose a lifetime between one minute and one day |
| `/share live` or `/share live 1h` | Review the initial messages and explicitly enable automatic updates |
| `/update <id>` | Replace this chat's selection at the same URL and original expiry |
| `/share list` or `/shares` | List active IDs, modes, UTC expiry times and this conversation’s public links |
| `/unshare` | Revoke all links for the current conversation |
| `/unshare <id>` | Revoke one link by its 12-character ID |

The commands instruct the agent to run `opencode-share` in the current
session. The direct shell actions are `preview [live] [duration]`, `update <id>`, `list` and
`revoke [id]`. The preview reads OPENCODE_SESSION_ID from the shell tool.

OpenCode displays a private preview and a reserved Tailscale URL. The reserved link returns no chat until publication. Open the 10-minute preview on the host PC. Add an optional public title. Inspect the text, uncheck
messages to exclude and press Publish. Copy the public URL from the result
page. Anyone with the link can read and copy the snapshot without joining
your tailnet. The URL includes your Tailscale hostname. Static snapshots are the default.
Each new link gets its own URL and expiry.

### Updating an existing link

Run `/share list` and copy the 12-character ID. In the original conversation,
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
