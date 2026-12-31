{
  config,
  pkgs,
  lib,
  ...
}:
let
  cfg = config.services.localAI;
  uname = cfg.user;
  sd = pkgs.stable-diffusion-cpp.override { cudaSupport = true; };
  worker = import ../../package.nix { inherit pkgs; };
  pins = builtins.fromJSON (builtins.readFile ../../src/image-models.json);
  weights =
    { repo, revision, file, sha256 }:
    pkgs.fetchurl {
      url = "https://huggingface.co/${repo}/resolve/${revision}/${file}";
      inherit sha256;
    };
in
{
  config = lib.mkIf cfg.enable {
    # Expose only media tools and fixed-provider web search. Do not enable llama.cpp's general agent tools.
    services.llama-cpp.settings = {
      cors-origins =
        "http://localhost:5030,http://127.0.0.1:5030,http://localhost:8080,http://127.0.0.1:8080"
        + lib.optionalString (cfg.tailnetHost != null) ",https://${cfg.tailnetHost}";
      mcp-servers-config = toString (
        pkgs.writeText "qwen-tools.json" (
          builtins.toJSON {
            mcpServers.qwen = {
              command = "${worker}/bin/qwen-image-tool";
              timeout_ms = 680000;
            };
            mcpServers.tinyfish = {
              command = "${worker}/bin/qwen-image-tool";
              args = [ "--search-only" ];
              timeout_ms = 30000;
            };
          }
        )
      );
    };

    # Keep arbitrary reference image downloads isolated from inference.
    systemd.services.qwen-reference = {
      description = "Local browser reference image importer";
      wantedBy = [ "multi-user.target" ];
      serviceConfig = {
        ExecStart = "${worker}/bin/qwen-reference";
        DynamicUser = true;
        PrivateTmp = true;
        ProtectHome = true;
        ProtectSystem = "strict";
        NoNewPrivileges = true;
        MemoryMax = "1G";
        LimitCORE = 0;
        Restart = "on-failure";
      };
    };

    systemd.services.qwen-image = {
      description = "Local Qwen Image Turbo web interface";
      wantedBy = [ "multi-user.target" ];
      after = [ "llama-cpp.service" ];
      environment = {
        QWEN_TAILNET_HOST = if cfg.tailnetHost == null then "" else cfg.tailnetHost;
        CUDA_CACHE_DISABLE = "1";
        GIF_FONT = "${pkgs.dejavu_fonts.minimal}/share/fonts/truetype/DejaVuSans.ttf";
        GIF_FFMPEG = "${pkgs.ffmpeg}/bin/ffmpeg";
        SD_CLI = "${sd}/bin/sd-cli";
        VISION = weights pins.VISION;
        DENOISER = weights pins.DENOISER;
        ENCODER = weights pins.ENCODER;
        VAE = weights pins.VAE;
      };
      serviceConfig = {
        User = uname;
        ExecStart = "${worker}/bin/qwen-image";
        RuntimeDirectory = "qwen-image";
        RuntimeDirectoryMode = "0700";
        Restart = "on-failure";
        RestartSec = 5;
        PrivateTmp = true;
        ProtectHome = true;
        ProtectSystem = "strict";
        NoNewPrivileges = true;
        IPAddressDeny = "any";
        IPAddressAllow = "localhost";
      };
    };
  };
}
