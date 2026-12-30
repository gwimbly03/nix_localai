{
  config,
  lib,
  pkgs,
  ...
}:

let
  cfg = config.programs.localAI;
  inherit (config.lib.file) mkOutOfStoreSymlink;
in
{
  options.programs.localAI = {
    enable = lib.mkEnableOption "OpenCode with local Qwen profiles and media tools";
    configDir = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "Absolute directory containing editable AGENTS.md and models.ini. Leave null to manage them separately.";
    };
  };
  config = lib.mkIf cfg.enable {
    home.packages = [ pkgs.opencode ];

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
          builtins.toJSON {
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
                "${pkgs.python3}/bin/python3"
                "-I"
                "${../../tools/qwen-image-tool.py}"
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
                  name = "Qwen4 35B · ${settings.label}";
                  capabilities.tools = true;
                  limit = {
                    context = 65536;
                    output = if settings.id == profiles.deep.id then 16384 else 8192;
                  };
                }
              ) profiles;
            };
          };
      };
  };

}
