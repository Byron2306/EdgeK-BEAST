import json, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ara_ops as O

INFO = {
 "CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [["a.safetensors"], {}]}}, "input_order": {"required": ["ckpt_name"]}},
 "CLIPTextEncode": {"input": {"required": {"text": ["STRING", {"multiline": True}], "clip": ["CLIP", {}]}}, "input_order": {"required": ["text", "clip"]}},
 "KSampler": {"input": {"required": {"model": ["MODEL", {}], "seed": ["INT", {"control_after_generate": True}], "steps": ["INT", {}],
   "cfg": ["FLOAT", {}], "sampler_name": [["euler"], {}], "scheduler": [["normal"], {}], "positive": ["CONDITIONING", {}],
   "negative": ["CONDITIONING", {}], "latent_image": ["LATENT", {}], "denoise": ["FLOAT", {}]}},
   "input_order": {"required": ["model", "seed", "steps", "cfg", "sampler_name", "scheduler", "positive", "negative", "latent_image", "denoise"]}},
 "EmptyLatentImage": {"input": {"required": {"width": ["INT", {}], "height": ["INT", {}], "batch_size": ["INT", {}]}}},
}
UI = {"nodes": [
 {"id": 4, "type": "CheckpointLoaderSimple", "mode": 0, "inputs": [], "widgets_values": ["a.safetensors"]},
 {"id": 6, "type": "CLIPTextEncode", "mode": 0, "title": "Positive", "inputs": [{"name": "clip", "link": 3}], "widgets_values": ["a cat"]},
 {"id": 7, "type": "CLIPTextEncode", "mode": 0, "inputs": [{"name": "clip", "link": 5}], "widgets_values": ["ugly"]},
 {"id": 10, "type": "Reroute", "mode": 0, "inputs": [{"name": "", "link": 9}]},
 {"id": 5, "type": "EmptyLatentImage", "mode": 0, "inputs": [], "widgets_values": [512, 768, 1]},
 {"id": 3, "type": "KSampler", "mode": 0, "inputs": [{"name": "model", "link": 1}, {"name": "positive", "link": 4},
   {"name": "negative", "link": 6}, {"name": "latent_image", "link": 2}], "widgets_values": [42, "randomize", 20, 7.0, "euler", "normal", 1.0]},
 {"id": 99, "type": "Note", "mode": 0, "widgets_values": ["hi"]}],
 "links": [[1, 4, 0, 3, 0, "MODEL"], [3, 4, 1, 6, 0, "CLIP"], [9, 4, 1, 10, 0, "CLIP"], [5, 10, 0, 7, 0, "CLIP"],
           [4, 6, 0, 3, 1, "CONDITIONING"], [6, 7, 0, 3, 2, "CONDITIONING"], [2, 5, 0, 3, 3, "LATENT"]]}

api, w = O.ui_to_api(UI, INFO)
assert api["3"]["inputs"]["seed"] == 42 and api["3"]["inputs"]["steps"] == 20 and api["3"]["inputs"]["cfg"] == 7.0, api["3"]
assert api["3"]["inputs"]["denoise"] == 1.0 and api["3"]["inputs"]["positive"] == ["6", 0]
assert api["7"]["inputs"]["clip"] == ["4", 1], api["7"]          # through reroute
assert "99" not in api and "10" not in api
assert api["6"]["_meta"]["title"] == "Positive"
assert O.is_api_format(api) and not O.is_api_format(UI)
ap = O.apply_overrides(api, [{"title": "Positive", "inputs": {"text": "a dog"}}, {"class_type": "KSampler", "input": "steps", "value": 30}])
assert api["6"]["inputs"]["text"] == "a dog" and api["3"]["inputs"]["steps"] == 30 and len(ap) == 2
O.apply_overrides(api, {"3.cfg": 4.5, "class:EmptyLatentImage.width": 640})
assert api["3"]["inputs"]["cfg"] == 4.5 and api["5"]["inputs"]["width"] == 640
try:
    O.apply_overrides(api, [{"node_id": "777", "inputs": {"x": 1}}]); raise SystemExit("should fail")
except ValueError:
    pass
s = O.summarize_graph(api)
assert s["samplers"][0]["positive"] == ["a dog"] and s["samplers"][0]["negative"] == ["ugly"], s["samplers"]
# bypass
UI2 = json.loads(json.dumps(UI)); UI2["nodes"][1]["mode"] = 4
api2, _ = O.ui_to_api(UI2, INFO)
assert "6" not in api2
for argv, ok in ((["journal", "ara-mcp", "50"], True), (["unit", "restart", "dio-comfyui-local"], False),
                 (["unit", "restart", "ara-bridge"], True), (["journal", "arda-ring0"], False), (["bash"], False),
                 (["wf-get", "x", "../../etc/passwd"], False), (["ps", "40;rm"], False)):
    try:
        O.ssh_validate("lenovo", argv); got = True
    except PermissionError:
        got = False
    assert got == ok, (argv, got)
print("ALL OK")
