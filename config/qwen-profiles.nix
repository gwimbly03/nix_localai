# Each family shares a single cached model across its three router IDs.
let
  family = id: name: label: vision: {
    fast = { inherit name label vision; id = "${id}-Fast"; mode = "Fast"; };
    balanced = { inherit id name label vision; mode = "Balanced"; };
    deep = { inherit name label vision; id = "${id}-Deep"; mode = "Deep"; };
  };
  qwen = family "Qwen4-35B-A3B-Uncensored" "Qwen4 35B" "Qwen4" true;
  nemo = family "NemoChonk-Nano-95B-A7B-Preview" "NemoChonk Nano 95B" "NemoChonk Nano" false;
  muse = family "Muse-Glimmer-1.5-30B-Uncensored" "Muse Glimmer 1.5 30B" "Muse Glimmer" true;
in
{
  profiles = qwen // {
    nemoFast = nemo.fast // { context = 16384; };
    nemoBalanced = nemo.balanced // { context = 16384; };
    nemoDeep = nemo.deep // { context = 16384; };
    museFast = muse.fast;
    museBalanced = muse.balanced;
    museDeep = muse.deep;
  };
  ini = builtins.readFile ../runtime/models.ini;
}
