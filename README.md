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
