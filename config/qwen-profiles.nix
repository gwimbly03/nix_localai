# The three router IDs share one pair of cached GGUF shards.
let
  balanced = "Qwen4-35B-A3B-Uncensored";
  profiles = {
    fast = {
      label = "Fast";
      id = "${balanced}-Fast";
    };
    balanced = {
      label = "Balanced";
      id = balanced;
    };
    deep = {
      label = "Deep";
      id = "${balanced}-Deep";
    };
  };
in
{
  inherit profiles;
  ini = builtins.readFile ../runtime/models.ini;
}
