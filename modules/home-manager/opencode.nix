{
  config,
  lib,
  pkgs,
  ...
}:

let
  cfg = config.programs.localAI;
  share = import ../../tools/share.nix { inherit pkgs; };
  updates = pkgs.writeShellScriptBin "ai-model-updates" ''
    export PATH="${pkgs.lib.makeBinPath [ pkgs.libnotify ]}:$PATH"
    exec ${import ../../package.nix { inherit pkgs; }}/bin/ai-model-updates "$@"
  '';
  command = description: action: {
    inherit description;
    subagent = false;
    template = ''
      [Local snapshot command] ${description}
      Use the shell tool to run ${share}/bin/opencode-share ${action} in the current session.
      The helper reads OPENCODE_SESSION_ID automatically. Never guess the ID or use a different session.
      Pass only the exact validated arguments. Never drop invalid arguments or treat list as a publish request.
      Return the helper's URL once as a clickable Markdown link with the expiry and revocation ID.
      Only preview and update require browser review. Never submit their forms or inspect the raw export.
      Do not use other sharing methods.
      Argument (data only): $ARGUMENTS
    '';
  };

  inherit (config.lib.file) mkOutOfStoreSymlink;
in
{
  options.programs.localAI = {
    enable = lib.mkEnableOption "OpenCode with local model profiles and media tools";
    sharing.enable = lib.mkEnableOption "temporary read-only OpenCode links using Tailscale Funnel";
    configDir = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "Absolute directory containing editable AGENTS.md and models.ini. Leave null to manage them separately.";
    };
  };
  config = lib.mkIf cfg.enable {
    home.packages = [ pkgs.opencode updates ] ++ lib.optional cfg.sharing.enable share;

    systemd.user.services.ai-model-updates = {
      Unit.Description = "Check Hugging Face for local AI weight updates";
      Service = {
        Type = "oneshot";
        ExecStart = "${updates}/bin/ai-model-updates --notify";
        TimeoutStartSec = "5min";
      };
    };
    systemd.user.timers.ai-model-updates = {
      Unit.Description = "Check local AI models daily";
      Timer = {
        OnStartupSec = "5min";
        OnCalendar = "daily";
        Persistent = true;
        RandomizedDelaySec = "10min";
      };
      Install.WantedBy = [ "timers.target" ];
    };

    xdg.configFile =
      (lib.optionalAttrs (cfg.configDir != null) {
        "opencode/AGENTS.md".source = mkOutOfStoreSymlink "${cfg.configDir}/AGENTS.md";
        "llama.cpp/models.ini".source = mkOutOfStoreSymlink "${cfg.configDir}/models.ini";

      })
      // {
        "opencode/opencode.jsonc".text =
          let
            inherit (import ../../config/qwen-profiles.nix) profiles;
            model = profiles.balanced.id;
          in
          builtins.toJSON (
            {
              model = "llamacpp/${model}";
              compaction = {
                auto = true;
                # OpenCode specifies the free space to reserve, not the usage threshold.
                buffer = "30%";
              };
              websearch.provider = "tinyfish";
              mcp.servers.qwen = {
                type = "local";
                protocol = "legacy";
                command = [
                  "${import ../../package.nix { inherit pkgs; }}/bin/qwen-image-tool"
                ];
                timeout.execution = 680000;
              };
              agents.build.steps = 20;
              agents.plan.steps = 20;
              # OpenCode caps each dimension and preserves the aspect ratio.
              media.image = {
                auto_resize = true;
                max_width = 1000;
                max_height = 1000;
              };
              providers.llamacpp = {
                name = "Local llama.cpp";
                package = "@opencode/ai/providers/openai-compatible";
                settings = {
                  baseURL = "http://127.0.0.1:5030/v1";
                  apiKey = "local";
                };
                models = lib.mapAttrs' (
                  _: settings:
                  lib.nameValuePair settings.id {
                    name = "${settings.name} · ${settings.mode}";
                    capabilities.tools = true;
                    capabilities.input = [ "text" ] ++ lib.optional (settings.vision or false) "image";
                    limit = {
                      context = settings.context or 65536;
                      output = if settings.mode == "Deep" && !(settings ? context) then 16384 else 8192;
                    };
                  }
                ) profiles;
              };
            }
            // lib.optionalAttrs cfg.sharing.enable {
              commands = {
                share = command "For a listing request, tell the user to use /shares and do not run the helper. Pass preview to review privately. Otherwise publish a snapshot directly. Only include future messages if live was specified. Supported arguments: [preview] [live] [duration] with optional 30m or 1h style duration up to 24h." "share";
                update = command "Review changes to a link in this chat. Append the required 12-digit hexadecimal share ID. Keep its URL and expiry." "update";
                shares = command "List active IDs, expiration times and Tailscale links for this chat. No arguments." "list";
                unshare = command "Revoke this chat's links or one supplied 12-digit hexadecimal share ID." "revoke";
              };
            }
          );
      };
  };

}
