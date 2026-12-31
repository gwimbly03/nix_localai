{
  config,
  pkgs,
  lib,
  ...
}:

let
  cfg = config.services.localAI;
  uname = cfg.user;
  home = config.users.users.${uname}.home;
  models = cfg.modelsDir;
  presets = cfg.presetsDir;
  server = pkgs.llama-cpp; # Keep the existing patched browser UI on its matching npm lockfile.
  profileLabels = lib.mapAttrs' (
    _: profile: lib.nameValuePair profile.id "${profile.label} · ${profile.mode}"
  ) (import ../../config/qwen-profiles.nix).profiles;
  # Reuse the pinned source, lockfile cache and build command, without CUDA.
  chatUI = pkgs.stdenvNoCC.mkDerivation {
    pname = "llama-chat-ui";
    inherit (server)
      version
      src
      npmDeps
      npmRoot
      preConfigure
      ;
    nativeBuildInputs = builtins.filter (
      input: lib.hasPrefix "nodejs" (lib.getName input) || lib.getName input == "npm-config-hook"
    ) server.nativeBuildInputs;
    postPatch = ''
      chat=ui/apps/chat/src/lib
      # Profile suffixes normally become hidden tags. Label the visible name
      # instead, keeping the raw router ID for API requests and saved chats.
      cat > "$chat/utils/local-profile-label.ts" <<'TS'
      const labels: Record<string, string> = ${builtins.toJSON profileLabels};
      export function profileLabel(id: string): string | undefined {
        return Object.hasOwn(labels, id) ? labels[id] : undefined;
      }
      TS
      substituteInPlace "$chat/components/app/models/ModelId.svelte" \
        --replace-fail '<script lang="ts">' '<script lang="ts">
          import { profileLabel } from "#lib/utils/local-profile-label.ts";' \
        --replace-fail 'name={parsed.modelName ?? modelId}' 'name={profileLabel(modelId) ?? parsed.modelName ?? modelId}'
      substituteInPlace "$chat/utils/model-list.ts" \
        --replace-fail 'export function filterModelOptions(' 'import { profileLabel } from "./local-profile-label.ts";
      export function filterModelOptions(' \
        --replace-fail 'option.model.toLowerCase().includes(term) ||' \
          'profileLabel(option.model)?.toLowerCase().includes(term) || option.model.toLowerCase().includes(term) ||'

      # A cached picker can see new router IDs before it knows their labels.
      # Activate after precaching, without forcing a reload during a chat.
      substituteInPlace ui/apps/chat/src/service-worker/index.ts \
        --replace-fail "cache: 'reload' }))))" "cache: 'reload' })))).then(() => self.skipWaiting())" \
        --replace-fail 'key !== CACHE' "key.startsWith('llama-ui-') && key !== CACHE" \
        --replace-fail 'event.respondWith(' 'if (event.request.mode === "navigate") {
          event.respondWith(fetch(event.request, { cache: "no-store" }).catch(async () => {
            const cached = await (await caches.open(CACHE)).match(url.pathname);
            return cached ?? Response.error();
          }));
          return;
        }
        event.respondWith('

      # Router ui_settings only seed new profiles. Update existing profiles
      # once as well, then leave subsequent browser preferences alone.
      node --input-type=module - "$chat" <<'JS'
      import fs from 'node:fs';
      const root = process.argv[2];
      // Both agentic and plain chats normalize messages, sometimes twice.
      const guidance = ${builtins.toJSON (import ../../config/guidance.nix { inherit lib; })};
      const chatService = root + '/services/chat.service.ts';
      const chatSource = fs.readFileSync(chatService, 'utf8');
      const hook = 'return dropIncompleteToolCalls(converted);';
      if (chatSource.split(hook).length !== 2) throw Error('Check chat normalization');
      fs.writeFileSync(chatService, chatSource.replace(hook, () => `
        const guidance = ''${JSON.stringify(guidance)};
        const index = converted.findIndex(m => m.role === MessageRole.SYSTEM);
        if (index < 0) {
          converted.unshift({ role: MessageRole.SYSTEM, content: guidance });
        } else {
          const system = converted[index];
          if (typeof system.content === 'string' && !system.content.includes(guidance)) {
            converted[index] = { ...system, content: guidance + "\\n\\n" + system.content };
          }
        }
        ''${hook}`));
      const defaults = {
        AGENTIC_AUTO_COMPACT: true,
        AGENTIC_AUTO_COMPACT_BUDGET_PERCENT: 70,
        MAX_IMAGE_RESOLUTION: 1,
        AGENTIC_MAX_TURNS: 5
      };
      const file = root + '/constants/settings.constants.ts';
      let source = fs.readFileSync(file, 'utf8');
      for (const [key, value] of Object.entries(defaults)) {
        const pos = source.indexOf('key: SETTINGS_KEYS.' + key + ',');
        const start = source.lastIndexOf('defaultValue: ', pos);
        const end = source.indexOf(',', start);
        if (start < 0 || end >= pos || source.slice(start, pos).includes('key: SETTINGS_KEYS.'))
          throw Error('Check llama.cpp setting ' + key);
        source = source.slice(0, start) + 'defaultValue: ' + value + source.slice(end);
      }
      fs.writeFileSync(file, source);
      const store = root + '/stores/settings/index.svelte.ts';
      const settings = fs.readFileSync(store, 'utf8');
      const anchor = 'this.userOverrides = new Set(savedOverrides);';
      if (settings.split(anchor).length !== 2) throw Error('Check llama.cpp settings loader');
      const keys = Object.keys(defaults).map(k => 'SETTINGS_KEYS.' + k).join(', ');
      fs.writeFileSync(store, settings.replace(anchor, anchor + `
        const marker = 'localAI.contextDefaults.v1';
        if (!localStorage.getItem(marker)) {
          for (const key of [''${keys}]) {
            setConfigValue(this.config, key, getConfigValue(SETTING_CONFIG_DEFAULT, key));
            this.userOverrides.delete(key);
          }
          this.saveConfig();
          localStorage.setItem(marker, '1');
        }`));
      JS

      # Use the browser's opaque-origin worker, never host shell access.
      cp ${../../web/animation-sandbox.ts} "$chat/services/animation-sandbox.ts"
      substituteInPlace "$chat/extensions/built-in-tools/browser.ts" \
        --replace-fail 'function definitions(): OpenAIToolDefinition[] {' \
          'import { animationTool, animate } from "#lib/services/animation-sandbox.ts";
          function definitions(): OpenAIToolDefinition[] {' \
        --replace-fail 'buildGetDatetimeToolDefinition(),' 'animationTool, buildGetDatetimeToolDefinition(),' \
        --replace-fail 'switch (call.name) {' \
          'if (call.name === animationTool.function.name) return animate(args.code, signal);
          switch (call.name) {'

      # A tool-only step can have no text deltas. Advance the stream identity
      # when the assistant node changes so completion clears the correct timer.
      substituteInPlace "$chat/stores/chat/index.svelte.ts" \
        --replace-fail 'currentMessageId = msg.id;' \
          'currentMessageId = msg.id;
          this.setChatStreaming(convId, streamedContent, currentMessageId, effectiveModel);'

      # Finish with a normal assistant node after the saved tool attachments.
      # Emit it locally, without starting another model stream.
      substituteInPlace ui/lib/harness/src/harness.ts \
        --replace-fail 'const toolCalls = toToolCalls(partialCalls);' \
          'const toolCalls = toToolCalls(partialCalls);
          let imagesReady = toolCalls.length > 0;' \
        --replace-fail 'yield { result, skipped: false, toolCall, type: "tool_result" };' \
          'imagesReady = imagesReady && ["qwen_generate_image", "qwen_create_gif", "animate_local_image"].includes(toolCall.function.name) &&
            !result.isError && Array.isArray(result.details) &&
            result.details.some(item => item?.base64Url?.startsWith("data:image/"));
          yield { result, skipped: false, toolCall, type: "tool_result" };' \
        --replace-fail 'turn++;' \
          'if (imagesReady) {
            const confirmation = toolCalls.length > 1 ? "Images ready." :
              toolCalls[0].function.name === "qwen_generate_image" ? "Image ready." : "GIF ready.";
            yield { type: "turn_start", turn: turn + 2 };
            yield { type: "text", delta: confirmation };
            yield { type: "message", content: confirmation, final: true };
            yield done("complete");
            return;
          }
          turn++;'
    '';
    configurePhase = ''
      runHook preConfigure
    '';
    dontBuild = true;
    installPhase = ''
      test -s ui/apps/chat/dist/index.html
      cp -r ui/apps/chat/dist "$out"
    '';
  };
in
{
  config = lib.mkIf cfg.enable {
    environment.etc."llama-ui".source = chatUI;
    environment.systemPackages = [
      (pkgs.writeShellScriptBin "qwen" ''
        exec ${import ../../package.nix { inherit pkgs; }}/bin/qwen "$@"
      '')
      (pkgs.writeShellScriptBin "muse" ''
        exec ${import ../../package.nix { inherit pkgs; }}/bin/qwen --muse "$@"
      '')
      (pkgs.writeShellScriptBin "nemo" ''
        exec ${import ../../package.nix { inherit pkgs; }}/bin/qwen --nemo "$@"
      '')
    ];

    services.llama-cpp = {
      enable = true;
      package = (import ./llama-server.nix { inherit pkgs; inherit (cfg) cudaArchitecture; }).overrideAttrs (old: {
        # Allow a 100 MiB image after base64 encoding plus chat history.
        postPatch = (old.postPatch or "") + ''
          substituteInPlace vendor/cpp-httplib/httplib.h \
            --replace-fail '#define CPPHTTPLIB_PAYLOAD_MAX_LENGTH (100 * 1024 * 1024)' \
                           '#define CPPHTTPLIB_PAYLOAD_MAX_LENGTH (256 * 1024 * 1024)'
        '';
      });
      settings = {
        host = "127.0.0.1";
        port = 5030;
        path = "/etc/llama-ui";
        models-dir = models;
        models-preset = "${presets}/models.ini";
        models-max = cfg.maxLoadedModels;
        # Queue requests so concurrent prompts don't exhaust the shared KV cache.
        parallel = 1;
        sleep-idle-seconds = 300;
      };
    };

    systemd.services.llama-cpp = {
      restartTriggers = [ ../../runtime/models.ini ];
      wantedBy = lib.mkForce [ "multi-user.target" ];
      serviceConfig = {
        # Only expose the two model directories from the user's home.
        User = uname;
        DynamicUser = lib.mkForce false;
        RemoveIPC = lib.mkForce false;
        ProtectHome = lib.mkForce "tmpfs";
        BindReadOnlyPaths = [
          models
          presets
        ];
      };
    };

    systemd.services.llama-steam-unload = lib.mkIf cfg.steamUnload {
      description = "Unload local inference models on Steam game launch";
      wantedBy = [ "multi-user.target" ];
      after = [ "llama-cpp.service" ];
      path = [
        pkgs.coreutils
        pkgs.curl
        pkgs.jq
      ];
      serviceConfig = {
        User = uname;
        Restart = "always";
        RestartSec = 5;
      };
      script = ''
        api=http://127.0.0.1:5030/models
        # Follow rotations and ignore previous launches at startup.
        tail -n 0 -F "${home}/.steam/steam/logs/gameprocess_log.txt" |
          while IFS= read -r line; do
            [[ "$line" == *"adding PID "*"SteamLaunch AppId="* ]] || continue
            if [[ -d /run/qwen-image ]]; then touch /run/qwen-image/steam || true; fi
            curl -fsS --max-time 5 "$api" |
              jq -c '.data[] | select(.status.value == "loaded" or .status.value == "loading") | {model: .id}' |
              while IFS= read -r payload; do
                curl -fsS --max-time 30 --json "$payload" "$api/unload" ||
                  echo "Steam launch detected but model unload failed" >&2
              done
          done
      '';
    };
  };
}
