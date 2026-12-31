# Each family shares a single cached model across its three router IDs.
let
  family = id: name: label: {
    fast = { inherit name label; id = "${id}-Fast"; mode = "Fast"; };
    balanced = { inherit id name label; mode = "Balanced"; };
    deep = { inherit name label; id = "${id}-Deep"; mode = "Deep"; };
  };
  qwen = family "Qwen4-35B-A3B-Uncensored" "Qwen4 35B" "Qwen4";
  muse = family "Muse-Glimmer-1.5-30B-Uncensored" "Muse Glimmer 1.5 30B" "Muse Glimmer";
in
{
  profiles = qwen // {
    museFast = muse.fast;
    museBalanced = muse.balanced;
    museDeep = muse.deep;
  };
  ini = builtins.readFile ../runtime/models.ini;
}
