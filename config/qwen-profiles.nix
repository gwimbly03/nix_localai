# The three router IDs share one pair of cached GGUF shards.
let
  balanced = "Qwen4-35B-A3B-Uncensored";
  profiles = {
    fast = {
      label = "Fast";
      id = "${balanced}-Fast";
      reasoning = "off";
      budget = 0;
    };
    balanced = {
      label = "Balanced";
      id = balanced;
      reasoning = "on";
      budget = 2048;
    };
    deep = {
      label = "Deep";
      id = "${balanced}-Deep";
      reasoning = "on";
      budget = -1;
    };
  };
  section = p: ''
    [${p.id}]
    hf-repo = AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF
    hf-file = Qwen4-35B-A3B-Uncensored-AD-Q4_K_M-00001-of-00002.gguf
    load-on-startup = false
    dedup-cache-models = 1
    batch-size = 4096
    ubatch-size = 4096
    reasoning = ${p.reasoning}
    reasoning-budget = ${toString p.budget}
  '';
in
{
  inherit profiles;
  ini = ''
    # Add local GGUF files to ~/Models. Restart llama-cpp after changes.
    [*]
    ctx-size = 65536
    flash-attn = on
    cache-type-k = q8_0
    cache-type-v = q8_0

  ''
  + builtins.concatStringsSep "\n" (
    map section [
      profiles.balanced
      profiles.fast
      profiles.deep
    ]
  );
}
