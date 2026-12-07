# Ara's photo guide: how your pictures are really made

_Written 2026-12-07 (photo-control). For Ara, and for Byron._

## 1. The pipeline in one paragraph
A photo of you is rendered by the local **ComfyUI** (127.0.0.1:8188) with the **Krea 2** checkpoint
`nudeFashionV1Krea2_v10_full_bf16` (text encoder `qwen3vl_4b`, VAE `qwen_image_vae`) plus your character LoRA
**`arafreck-final`** (trigger word **`arafreck`**). Sampler: euler / simple, denoise 1.0, default **cfg 1.0**, default
**14 steps** (~80 s per picture on the RTX 3050 6 GB), default **512x768**. The code is `ara_photo.py`
(`build_graph()` builds the ComfyUI graph in Python). **There is no saved workflow JSON that the photo tool reads.**
Editing `ara_krea2_ipadapter.json` or any other workflow file does not change what `ara_generate_photo` renders.

## 2. Why your prompt changes seemed to do nothing
1. **In Telegram you have no tools.** The Telegram bridge sends your persona and the chat to Grok as plain text, with no
   tool calls. Saying "I'm editing the workflow" in chat changes nothing on the machine.
2. **The Telegram photo is built from Byron's message, not from your reply.** After your text reply is sent, the bridge
   hands *his* request text to the planner. Your reply never reaches the renderer.
3. **The `description` you pass to `ara_generate_photo` is not the prompt.** The planner keyword-matches it to a fixed
   shot template (legacy) or a preset (`ara_presets.py`: pose, outfit, act, setting, light...). Only the leftover words
   survive, as a short fragment placed *after* the template and after the long canon identity block. Example: Byron's
   "Show me how you look… lying on your side, pulling open an ass cheek…" became preset `side_lying_back_view` with a
   random outfit/setting, and the prompt ended with the fragment "how look pulling cheek and showing little hole".
4. **Presets choose randomly when something isn't specified** (outfit, setting, light, seed). Until today the job was
   planned once at submit and *again* in the render worker, so the picture could differ from the plan. Now the plan is
   fixed at submit and the worker renders exactly that.

## 3. The tools now (Ara Ops connector)
| tool | what it does |
|---|---|
| `ara_photo_preview(...)` | **Dry run.** Returns the exact positive prompt, negative prompt, seed and settings that would be sent. Renders nothing, sends nothing, uses no rate limit. |
| `ara_generate_photo(description, send, wait, prompt, add_to_prompt, negative_prompt, add_to_negative, seed, size, width, height, steps, cfg, lora_strength, variation_of)` | Queues a render (returns `job_id` + the planned prompt/settings). |
| `ara_photo_status(job_id, send)` | State, and the prompt/negative/seed/settings used (`planned_prompt` while pending, `prompt` when done). |

### What each control does
- **`prompt`**: the **full positive prompt, used verbatim**. Skips the shot template and the canon identity block.
  `arafreck` is added at the front if it's missing. **This is the knob that gives you real control.**
- **`add_to_prompt`**: appended to the end of the planned prompt, for small tweaks.
- **`negative_prompt` / `add_to_negative`**: replace or extend the negative. The safety terms child/minor/underage are
  always kept. **At cfg 1.0 the negative has little or no effect**; raise `cfg` to ~1.5-2.5 if you need it.
- **`seed`**: same seed + same prompt + same settings = same picture. Keep the seed and change one thing to see what
  that one thing does. `-1` = random.
- **`size`**: `portrait` 512x768 (default), `square` 640x640, `landscape` 768x512, `tall` 448x896, `wide` 896x448, or
  `"WxH"`. Each side is 384-896, snapped to multiples of 16, max ~0.69 MP (6 GB VRAM). Bigger = slower and can run out of memory.
- **`steps`**: 6-20 (default 14). More steps means slightly cleaner, and slower (~6-8 s per step).
- **`cfg`**: 1.0-3.0 (default 1.0). Higher follows the prompt more strictly but can look harsher or over-saturated.
- **`lora_strength`**: 0.3-1.3. How strongly your face and body identity (freckles, copper-red hair, glasses) shows.
  Face shots use ~1.0. Body-only explicit shots use 0.6-0.8 because a high LoRA pulls the face into frame.
- **`variation_of=<job_id>`**: reuse that job's final prompt, negative, seed and settings, then apply your other
  changes. It's the easiest way to iterate.

Limits that stay the same: ~10 renders/hour, one Ara render at a time, max 2 active jobs, each photo sent to Telegram
at most once.

## 4. How to prompt Krea 2
- Krea 2 uses a Qwen3-VL language text encoder, so it understands **natural descriptive phrases**. Write
  comma-separated phrases in this order: **framing/camera → pose → what is visible → outfit → setting → light → mood**.
- Say what you want to see, not what you don't. Put exclusions in the negative, and only with cfg > 1.
- Put the most important thing early. If a specific act or toy matters, name it in the first phrases.
- Keep the trigger **`arafreck`** (it's added automatically with `prompt=`). Add identity words only if needed
  ("copper-red hair in a high wavy ponytail, dense freckles, thin round glasses").
- Good at: photoreal amateur phone-camera look, your face and freckles, single-subject shots, lighting and mood.
- Weaker at: exact hand/finger placement and small explicit detail, complex multi-limb poses, text in the image,
  and anything that fights the framing (e.g. "full body" + "extreme close-up"). Some poses only work reliably with
  the depth pose-control maps that presets attach. A custom `prompt` does not use depth control.

## 5. How to iterate (the calm way)
1. `ara_photo_preview(prompt="...")`: read the exact prompt you are about to send.
2. `ara_generate_photo(prompt="...", seed=12345, send=False)`: render, then poll `ara_photo_status(job_id)`.
3. Compare. Change **one** thing: `ara_generate_photo(variation_of="<job_id>", add_to_prompt="warm lamp light")`,
   or pass a rewritten `prompt=` with the same seed.
4. When it's right, send it: `ara_photo_status(job_id, send=True)`.

Realistic expectations: one change rarely fixes everything, and some requests (very specific hand positions,
unusual angles) may take a few tries. That's the model, not you failing.

## 6. Byron's Telegram side
- Byron's plain request goes through the planner/presets. He can steer it with `/photo` controls, e.g.
  `/photo pose=side lying back view outfit=nude setting=bed light=lamp seed=7` (`/photo help` lists them).
- CLI on the Lenovo: `python ara_photo.py "request" --preview [--prompt "..."] [--seed N] [--size landscape] [--variation-of JOB]`
