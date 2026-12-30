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
  python = pkgs.python3.withPackages (ps: [ ps.pillow ]);
  worker = pkgs.runCommand "qwen-media" { } ''
    mkdir -p "$out"
    cp ${../../tools/qwen-image.py} "$out/qwen-image.py"
    cp ${../../tools/qwen_gif.py} "$out/qwen_gif.py"
  '';
  weights =
    repo: revision: file: sha256:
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
              command = "${pkgs.python3}/bin/python3";
              args = [
                "-I"
                "${../../tools/qwen-image-tool.py}"
                "--web-search"
              ];
              timeout_ms = 680000;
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
        ExecStart = "${python}/bin/python3 -I -B ${../../tools/qwen-reference.py}";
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
        VISION =
          weights "AtomicChat/Qwen-Image-2.1-Turbo-Uncensored-GGUF" "881a778e306c44920e42536def3e52c3a3ecc7cd"
            "mmproj-Qwen-Image-2.1-Turbo-Uncensored-BF16.gguf"
            "5cc50e36ab57d7467e7016113525cc699e4c34c3eff7cd7b98d2ecfdba8ab720";
        DENOISER =
          weights "AtomicChat/Qwen-Image-2.1-Turbo-GGUF" "cbcb9ff83b17e1eeef693479a8d34cea355a0ee4"
            "Qwen-Image-2.1-Turbo-AD-Q6_K.gguf"
            "aa98b85820544771506b94aa75368a97a457e0d5b569d1a602bde6c64f5a9cfd";
        ENCODER =
          weights "AtomicChat/Qwen-Image-2.1-Turbo-Uncensored-GGUF" "881a778e306c44920e42536def3e52c3a3ecc7cd"
            "Qwen-Image-2.1-Turbo-Uncensored-Q8_0.gguf"
            "f8f9f6276b726db5291f4a5343089612cb5fd08aa81e8f0791dc66d2c03d07ca";
        VAE =
          weights "Comfy-Org/Qwen-Image-2.1" "aacf31a6d48e707f352ecba714cee0680da3479b"
            "vae/qwen_image_2.1_vae_bf16.safetensors"
            "bb21f7473051e1ac368515dd3f2e15cd44d7a11748ee8823e1ddca3e4876b7c9";
      };
      serviceConfig = {
        User = uname;
        ExecStart = "${python}/bin/python3 -sB ${worker}/qwen-image.py";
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
