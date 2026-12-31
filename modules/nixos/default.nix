{ config, pkgs, lib, ... }:
let
  cfg = config.services.localAI;
  home = config.users.users.${cfg.user}.home;
  inherit (lib) mkOption types;
in
{
  imports = [
    ./caddy.nix
    ./llama-cpp.nix
    ./qwen-image.nix
  ];

  options.services.localAI = {
    enable = lib.mkEnableOption "local CUDA inference, chat and image tools";
    user = mkOption {
      type = types.str;
      description = "Existing local account that owns the models and inference processes.";
    };
    cudaArchitecture = mkOption {
      type = types.nullOr (types.strMatching "[0-9]+");
      default = null;
      description = "Optional CUDA architecture for a machine-specific llama.cpp build.";
    };
    modelsDir = mkOption {
      type = types.str;
      default = "${home}/Models";
      defaultText = "Models under the selected user’s home";
      description = "Absolute path to the llama.cpp models directory.";
    };
    presetsDir = mkOption {
      type = types.str;
      default = "${home}/.config/llama.cpp";
      defaultText = ".config/llama.cpp under the selected user’s home";
      description = "Directory containing the host's models.ini presets.";
    };
    maxLoadedModels = mkOption {
      type = types.ints.positive;
      default = 1;
      description = "Maximum number of models loaded by llama.cpp simultaneously.";
    };
    steamUnload = lib.mkEnableOption "unloading models on Steam game launch";
    tailnetHost = mkOption {
      type = types.nullOr (types.strMatching "[a-zA-Z0-9.-]+");
      default = null;
      description = "Optional trusted HTTPS hostname. Configure Tailscale Serve on the host separately.";
    };
  };

  config = lib.mkIf cfg.enable {
    services.llama-cpp.settings.metrics = true;
    systemd.services.ai-metrics = {
      description = "Read-only AI performance counters";
      wantedBy = [ "multi-user.target" ];
      serviceConfig = {
        ExecStart = "${import ../../package.nix { inherit pkgs; }}/bin/metrics";
        DynamicUser = true;
        SupplementaryGroups = [ "video" ];
        ProtectHome = true;
        PrivateTmp = true;
        ProtectSystem = "strict";
        NoNewPrivileges = true;
        IPAddressDeny = "any";
        IPAddressAllow = "localhost";
        Restart = "on-failure";
      };
    };

    services.caddy.enable = true;
    services.caddy.extraConfig = lib.mkAfter ''
      http://:8080 {
        bind 127.0.0.1
        redir /metrics /metrics/ 308
        handle /metrics/data {
          reverse_proxy 127.0.0.1:5033
        }
        handle /metrics/ {
          header Cache-Control "no-store"
          root * ${pkgs.writeTextDir "metrics/index.html" (builtins.readFile ../../web/metrics.html)}
          file_server
        }
        redir /images /images/ 308
        handle /images/reference {
          reverse_proxy 127.0.0.1:5032
        }
        handle_path /images/* {
          reverse_proxy 127.0.0.1:5031
        }
        handle {
          # Keep browser MCP calls and embedded image requests on this origin.
          header +Content-Security-Policy "connect-src 'self' blob: data:; img-src 'self' blob: data:; form-action 'self'"
          root * /etc/llama-ui
          @chatAssets file {path} {path}/index.html
          handle @chatAssets {
            header Cache-Control "no-cache"
            file_server
          }
          handle {
            reverse_proxy 127.0.0.1:5030
          }
        }
      }
    '';
  };
}
