// Writing with a language model: rewrite one clip, or write the shots of a video from a description.
//
// Calls go from this browser straight to the endpoint the user names, through universal-llm-client
// (vendor/universal-llm-client.js), or to this ComfyUI, which runs a text model with its own Generate
// Text node. What is sent: the project's look and language, the cast's names, descriptions and pictures,
// the clips' fields, and any picture the user adds. No sound. A model that takes no pictures is asked
// again with the text alone. The settings, key included, stay in this browser's storage, never in a project.

const STORE = "h3take.writer";
const PRESETS_STORE = "h3take.writer.presets";
const LIBRARY = "./vendor/universal-llm-client.js";

export const PRESET_FORMAT = "h3take.director-presets.v1";
export const PRESET_SCOPES = ["shared", "planner", "enhancer", "analyzer"];
const CUSTOM_PRESET_LIMIT = 32;
const PRESET_TOP_KEYS = new Set(["id", "name", "summary", "instructions", "builtin"]);
const PRESET_SCOPE_SET = new Set(PRESET_SCOPES);

// Starter instruction presets. Presets carry directing instructions only — never provider addresses, models or keys.
export const BUILTIN_PRESETS = Object.freeze([
  Object.freeze({
    id: "default",
    name: "Balanced H3 (Default)",
    summary: "Standard MiniMax H3 writing rules with no extra style bias.",
    builtin: true,
    instructions: Object.freeze({ shared: "", planner: "", enhancer: "", analyzer: "" }),
  }),
  Object.freeze({
    id: "cinematic",
    name: "Cinematic Coverage",
    summary: "Motivated camera movement, varied shot sizes, and grounded diegetic sound.",
    builtin: true,
    instructions: Object.freeze({
      shared: "Favor natural film grammar: concrete lighting motivation, physical blocking, and grounded environmental sound over generic adjectives.",
      planner: "Vary shot sizes deliberately across the sequence (wide establishing, medium interaction, tight insert/reaction) so consecutive cuts feel intentional.",
      enhancer: "Clarify spatial geography, light direction, and one clean camera move per shot; trim filler words so every sentence describes visible action.",
      analyzer: "Evaluate framing, eye-line and lighting continuity, camera motivation, and whether the shot reads clearly in a single continuous take.",
    }),
  }),
  Object.freeze({
    id: "tight-social",
    name: "Tight Hook & Pacing",
    summary: "Immediate visual hook, brisk 2.5–4.5 s beats, and concise spoken lines.",
    builtin: true,
    instructions: Object.freeze({
      shared: "Keep visuals immediate, uncluttered, and legible at a glance with clear foreground-background separation.",
      planner: "Open with a strong visual hook on shot 1, keep beats brisk (prefer 2.5 to 4.5 seconds unless dialogue needs more), and escalate energy cleanly toward the close.",
      enhancer: "Remove slow wind-ups so action starts on frame one, tighten spoken lines to punchy phrasing, and keep camera motion purposeful.",
      analyzer: "Check whether the first second hooks visually, whether dead air or static beats drag the pacing, and whether spoken lines fit the clip duration.",
    }),
  }),
  Object.freeze({
    id: "continuity-fix",
    name: "Continuity & Polish",
    summary: "Strict matching of wardrobe, props, lighting, and timeline check fixes across cuts.",
    builtin: true,
    instructions: Object.freeze({
      shared: "Preserve consistent wardrobe, props, lighting temperature, and setting geometry across adjacent shots unless an explicit scene change is requested.",
      planner: "Anchor recurring locations and props with identical concrete descriptors in every shot so independently rendered clips cut together cleanly.",
      enhancer: "Match the neighboring shots' light, wardrobe, and motion direction, and directly resolve any continuity or check issues mentioned.",
      analyzer: "Prioritize continuity breaks, background/place drift, lighting or wardrobe mismatches with neighbors, frozen/static motion risks, and audio-visual sync issues.",
    }),
  }),
]);

// The text model Comfy recommends for writing prompts for MiniMax H3, and where it comes from.
export const COMFY_MODEL = "qwen3.5_9b_w4a8_gptq.safetensors";
const COMFY_SOURCE = "Comfy-Org/MiniMax-H3-Image";

// Where a rewrite can be asked for: this ComfyUI, or one of the four wire protocols the client speaks.
// An empty address takes the client's own default.
export const PROVIDERS = [
  { id: "comfyui", title: "This ComfyUI", address: "", key: false, local: true,
    hint: "Runs a text model here, with ComfyUI's Generate Text node: nothing leaves this machine, and no key is needed. Comfy recommends "
      + COMFY_MODEL + " (6.8 GB, from " + COMFY_SOURCE + " on Hugging Face, in models/text_encoders). A shot takes seconds once the model is loaded; it waits for a render that is running." },
  { id: "openai", title: "OpenAI-compatible", address: "https://api.openai.com/v1", key: true, gpu: true,
    hint: "Any endpoint that speaks OpenAI Chat Completions: OpenAI, OpenRouter, LM Studio, vLLM, a llama.cpp server." },
  { id: "anthropic", title: "Anthropic", address: "https://api.anthropic.com", key: true, hint: "Anthropic's Messages API." },
  { id: "google", title: "Gemini", address: "", key: true, hint: "Google's Gemini API." },
  { id: "ollama", title: "Ollama", address: "http://localhost:11434", key: false, gpu: true,
    hint: "A local Ollama. It answers a web page only when OLLAMA_ORIGINS allows this address." },
];

export const FIELDS = ["action", "camera", "speaker", "dialogue", "sound", "music"];
export const LABELS = { name: "Name", action: "What happens", camera: "Camera", speaker: "Who speaks", dialogue: "What they say", sound: "Sound", music: "Music", seconds: "Seconds" };
export const LIMITS = { shots: [1, 12], seconds: [2, 8] };

function getStorage(storage) {
  if (storage !== undefined) return storage;
  try {
    if (typeof window !== "undefined" && window.localStorage) return window.localStorage;
    const desc = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
    return desc && "value" in desc ? desc.value : null;
  } catch (_) {
    return null;
  }
}

export function settings(storage) {
  let saved = {};
  const store = getStorage(storage);
  if (store) {
    try {
      saved = JSON.parse(store.getItem(STORE) || "{}") || {};
    } catch (_) {}
  }
  const type = PROVIDERS.some((p) => p.id === saved.type) ? saved.type : "comfyui";
  return { type, url: String(saved.url || ""), model: String(saved.model || ""), key: String(saved.key || ""), freeVram: saved.freeVram === true };
}

export function saveSettings(next, storage) {
  const store = getStorage(storage);
  if (!store) return false;
  try {
    store.setItem(STORE, JSON.stringify({ type: next.type, url: next.url.trim(), model: next.model.trim(), key: next.key.trim(),
      freeVram: Boolean(next.freeVram) }));
    return true;
  } catch (_) {
    return false;
  }
}

export const provider = (type) => PROVIDERS.find((p) => p.id === type) || PROVIDERS[0];

// Whether a rewrite can be asked for: a model is named, and a key is set where the protocol needs one.
// A local OpenAI-compatible server needs no key, so only the two hosted protocols insist on it.
export function ready(given = settings()) {
  if (!given.model.trim()) return false;
  return given.key.trim() !== "" || !["anthropic", "google"].includes(given.type);
}

async function client(given) {
  const { AIModel } = await import(LIBRARY);
  const entry = { type: given.type };
  if (given.url.trim()) entry.url = given.url.trim().replace(/\/+$/, "");
  if (given.key.trim()) entry.apiKey = given.key.trim();
  // Anthropic answers a web page only when the page says it means to call from one.
  if (given.type === "anthropic") entry.headers = { "anthropic-dangerous-direct-browser-access": "true" };
  return new AIModel({ model: given.model.trim() || "none", providers: [entry], retries: 0, timeout: 180000 });
}

// What a failed call means for someone who is not reading the console.
function explain(error, given) {
  const text = String(error?.message || error || "The request failed.");
  if (/(401|403)|authentication|unauthorized|api[ _-]?key/i.test(text)) {
    return "The endpoint refused the key. Check the key and the model's name." + (text.length < 200 ? " It said: " + text : "");
  }
  if (/failed to fetch|networkerror|load failed|econnrefused|unable to connect/i.test(text)) {
    return "No answer from " + (given.url.trim() || provider(given.type).title) + ". Check the address, and that the endpoint accepts requests from a web page"
      + (given.type === "ollama" ? " (set OLLAMA_ORIGINS for Ollama)." : ".");
  }
  return text.length > 400 ? text.slice(0, 400) + "..." : text;
}

// One answer from a text model run by this ComfyUI: a small graph of its own Generate Text node, put at the front
// of the queue. The settings follow Comfy's own prompt-enhancer template, without its thinking: a 9B model asked
// to rewrite a long shot can think through all of its tokens and answer nothing, and without it answers in seconds.
async function uploadForComfy(picture, index) {
  const form = new FormData();
  form.append("image", picture.blob, "writer_" + Date.now().toString(36) + "_" + index + ".jpg");
  form.append("subfolder", "h3take_writer");
  form.append("overwrite", "true");
  const reply = await fetch("/upload/image", { method: "POST", body: form });
  if (!reply.ok) throw new Error("ComfyUI would not take a picture for the text model.");
  const made = await reply.json();
  return (made.subfolder ? made.subfolder + "/" : "") + made.name;
}

async function askComfy(given, system, user, pictures = []) {
  const graph = {
    "1": { class_type: "CLIPLoader", inputs: { clip_name: given.model.trim(), type: "minimax", device: "default" } },
    "2": { class_type: "PrimitiveStringMultiline", inputs: { value: system } },
    "3": { class_type: "TextGenerateV2", inputs: {
      clip: ["1", 0], prompt: user, max_length: 4096, sampling_mode: "on",
      "sampling_mode.temperature": 0.7, "sampling_mode.top_k": 20, "sampling_mode.top_p": 0.95, "sampling_mode.min_p": 0,
      "sampling_mode.repetition_penalty": 1, "sampling_mode.presence_penalty": 0, "sampling_mode.seed": Math.floor(Math.random() * 2 ** 31),
      thinking: false, use_default_template: true, mtp: "auto", system_prompt: ["2", 0] } },
    "4": { class_type: "PreviewAny", inputs: { source: ["3", 0] } },
  };
  for (const [index, picture] of pictures.entries()) {
    const id = String(10 + index);
    graph[id] = { class_type: "LoadImage", inputs: { image: await uploadForComfy(picture, index) } };
    graph["3"].inputs["images.image" + (index + 1)] = [id, 0];
  }
  let reply;
  try {
    reply = await fetch("/prompt", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ prompt: graph, front: true }) });
  } catch (_) {
    throw new Error("ComfyUI did not answer. Is it still running?");
  }
  const sent = await reply.json().catch(() => ({}));
  if (!reply.ok || !sent.prompt_id) {
    const said = JSON.stringify(sent.node_errors || sent.error || sent);
    if (/TextGenerateV2|PrimitiveStringMultiline|PreviewAny/.test(said) && /not found|does not exist|invalid prompt/i.test(said)) {
      throw new Error("This ComfyUI has no Generate Text node. Update ComfyUI, or choose another provider.");
    }
    if (/clip_name|value_not_in_list/i.test(said)) {
      throw new Error(given.model.trim() + " is not in ComfyUI's models/text_encoders. Comfy recommends " + COMFY_MODEL + ", from " + COMFY_SOURCE + " on Hugging Face.");
    }
    throw new Error("ComfyUI refused the request: " + said.slice(0, 300));
  }
  const until = Date.now() + 15 * 60 * 1000;
  while (Date.now() < until) {
    await new Promise((done) => setTimeout(done, 1000));
    const history = await fetch("/history/" + sent.prompt_id).then((r) => r.json()).catch(() => ({}));
    const entry = history[sent.prompt_id];
    if (!entry) continue;
    if (entry.status?.status_str === "error") {
      const last = (entry.status.messages || []).find((row) => row[0] === "execution_error")?.[1];
      throw new Error("The text model failed in ComfyUI: " + String(last?.exception_message || "see ComfyUI's log").slice(0, 300));
    }
    const text = entry.outputs?.["4"]?.text?.[0];
    if (typeof text === "string") {
      if (!text.trim()) throw new Error("The model answered with nothing. Try again, or another model.");
      return text;
    }
  }
  throw new Error("The text model had not answered after 15 minutes. ComfyUI may be busy with renders.");
}

// What the last answer saw: how many pictures went with it, whether the model had to do without them, and what
// became of ComfyUI's GPU memory when it was to be freed first.
let seen = { pictures: 0, blind: false, freed: null };
export const lastSeen = () => ({ ...seen });

// Whether the settings free this ComfyUI's GPU memory before a request: only for a protocol a model server on
// this machine can speak, since a hosted model needs none of it.
export const freesVram = (given) => Boolean(given.freeVram && provider(given.type).gpu);

// When Ollama shares the GPU with ComfyUI, ask it to unload the model as soon as it answers.
export const chatOptions = (given) =>
  given.type === "ollama" && freesVram(given) ? { parameters: { keep_alive: 0 } } : undefined;

const MB = 1024 * 1024;

async function gpuFree() {
  const stats = await fetch("/system_stats").then((reply) => reply.json());
  return (stats.devices || []).filter((device) => device.type !== "cpu").reduce((sum, device) => sum + (device.vram_free || 0), 0);
}

// Asks ComfyUI to unload its models and empty its cache, so a model server on the same GPU has room to write.
// ComfyUI does it between prompts, a moment after it is asked, so this waits until its free memory stops growing:
// at most ten seconds. Nothing is unloaded while a render runs or waits, since that render needs the models.
// Says "freed", "none" (nothing was loaded), "busy" or "failed". The next render loads the models again.
export async function freeComfyMemory() {
  try {
    const queue = await fetch("/queue").then((reply) => reply.json());
    if ((queue.queue_running || []).length || (queue.queue_pending || []).length) return "busy";
    const before = await gpuFree();
    const reply = await fetch("/free", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ unload_models: true, free_memory: true }) });
    if (!reply.ok) return "failed";
    let most = before;
    let still = 0;
    for (let tick = 0; tick < 40; tick++) {
      await new Promise((done) => setTimeout(done, 250));
      const now = await gpuFree();
      if (now > most + 64 * MB) {
        most = now;
        still = 0;
        continue;
      }
      still += 1;
      // Once memory came free, half a second without more ends the wait; with none, three seconds do.
      if (still >= (most > before + 256 * MB ? 2 : 12)) break;
    }
    return most > before + 256 * MB ? "freed" : "none";
  } catch (_) {
    return "failed";
  }
}

// One answer. With pictures, a model that cannot take them (a text-only model, or an endpoint that refuses
// images) is asked once more with the text alone, and lastSeen() says so — unless requirePictures is true,
// in which case describing images without seeing them would only guess.
async function ask(given, system, user, pictures = [], { requirePictures = false } = {}) {
  seen = { pictures: pictures.length, blind: false, freed: null };
  if (freesVram(given)) seen.freed = await freeComfyMemory();
  if (!pictures.length) return askOnce(given, system, user, []);
  try {
    return await askOnce(given, system, user, pictures);
  } catch (error) {
    if (requirePictures) {
      const msg = String(error?.message || error || "");
      if (/image|vision|multimodal|unsupported|media|content.*type/i.test(msg)) {
        throw new Error("This language model could not read the reference pictures. Choose a vision-capable model in Writing setup. (" + msg + ")");
      }
      throw error;
    }
    const text = await askOnce(given, system, user.replace(/\n\nPictures with this message[\s\S]*?\n\n/, "\n\n"), []).catch(() => null);
    if (text === null) throw error;
    seen = { ...seen, pictures: 0, blind: true };
    return text;
  }
}

async function askOnce(given, system, user, pictures) {
  if (given.type === "comfyui") return askComfy(given, system, user, pictures);
  const model = await client(given);
  try {
    const message = pictures.length
      ? [{ type: "text", text: user }, ...pictures.map((picture) => ({ type: "image_url", image_url: { url: picture.url } }))]
      : user;
    const reply = await model.chat(
      [{ role: "system", content: system }, { role: "user", content: message }],
      chatOptions(given),
    );
    const content = reply?.message?.content;
    const text = typeof content === "string" ? content
      : Array.isArray(content) ? content.map((part) => (typeof part === "string" ? part : part?.text || "")).join("") : "";
    if (!text.trim()) throw new Error("The model answered with nothing. Try again, or another model.");
    return text;
  } catch (error) {
    throw new Error(explain(error, given));
  } finally {
    try { await model.dispose?.(); } catch (_) {}
  }
}

// The models an endpoint lists, for the Model field. Not every endpoint lists any.
export async function listModels(given) {
  if (given.type === "comfyui") {
    // ComfyUI's text encoders, the recommended one first. Many are encoders only and cannot write.
    const found = await fetch("/models/text_encoders").then((r) => r.json()).catch(() => null);
    if (!Array.isArray(found)) throw new Error("ComfyUI did not list its text encoders.");
    return found.filter((name) => typeof name === "string").sort((a, b) => (b === COMFY_MODEL) - (a === COMFY_MODEL) || a.localeCompare(b));
  }
  const model = await client(given);
  try {
    return (await model.getModels()).filter((name) => typeof name === "string" && name).sort();
  } catch (error) {
    throw new Error(explain(error, given));
  } finally {
    try { await model.dispose?.(); } catch (_) {}
  }
}

export async function test(given) {
  const text = await ask(given, "You answer in one short sentence.", "Say that you are ready to write video shots.");
  return text.trim().split("\n")[0].slice(0, 200);
}

// The first JSON value in a model's answer, which may come wrapped in a code fence or in a sentence.
export function parseJson(text) {
  const cleaned = String(text).replace(/<think>[\s\S]*?<\/think>/gi, "").trim();
  const starts = [cleaned.indexOf("{"), cleaned.indexOf("[")].filter((at) => at >= 0);
  if (!starts.length) throw new Error("The model did not answer in the form asked for. Try again, or another model.");
  const start = Math.min(...starts);
  const close = cleaned[start] === "{" ? "}" : "]";
  for (let end = cleaned.lastIndexOf(close); end > start; end = cleaned.lastIndexOf(close, end - 1)) {
    try {
      return JSON.parse(cleaned.slice(start, end + 1));
    } catch (_) {}
  }
  throw new Error("The model did not answer in the form asked for. Try again, or another model.");
}

const RULES = `You write shots for MiniMax H3, a model that makes one video clip with sound from a text description.

A shot has these fields:
- action: what we see and hear, in the order it happens. One continuous shot, with no cuts inside it. Plain present tense. Be concrete about the people, the place, the light and the movement. Always in English, whatever language people speak.
- camera: the framing and the camera's movement, in a few words, such as "Close-up, handheld" or "Slow dolly out".
- speaker: who talks and how, such as "The barista, cheerful". Empty when nobody speaks.
- dialogue: the exact words spoken, in the language they are spoken in. Empty when nobody speaks. At most 2.5 words for each second of the shot.
- sound: the soundscape, such as "Rain on glass, distant thunder".
- music: music under the shot. Leave it empty unless music is asked for.

Rules:
- The project's look is added to every shot by the editor. Do not repeat it in action.
- A cast member is placed by writing @Name in action, exactly as the name is given. When a cast member speaks, speaker starts with @Name. Never invent a cast name.
- Text that must appear in the picture is spelled out, such as: a sign with the word OPEN in large white capital letters. Keep it to a few short words.
- Pictures may come with the message, each named. A cast member's picture shows how @Name looks. H3 is given that picture too, so do not describe their face, hair or build in action; do keep their clothes and the place true to it unless asked to change them. A picture the user added shows something they want: H3 does not see it, so put what matters from it into words.
- When someone sings, the sung words go in dialogue only. Describe the singing in action, how they sing and move, without quoting the lyrics.
- No shot lists, no numbered steps, no camera cuts, no markdown.
- Answer with JSON only, with no words before or after it.`;

const clean = (value, most = 4000) => String(value ?? "").replace(/\s+\n/g, "\n").trim().slice(0, most);

const isBuiltinId = (id) => BUILTIN_PRESETS.some((p) => p.id === id);

function slugId(raw, fallback = "preset") {
  const cleaned = String(raw ?? "").toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 64);
  return cleaned || fallback;
}

function clonePreset(preset) {
  const instructions = {};
  for (const scope of PRESET_SCOPES) instructions[scope] = clean(preset?.instructions?.[scope], 2000);
  return {
    id: String(preset.id),
    name: clean(preset.name, 80),
    summary: clean(preset.summary, 240),
    ...(preset.builtin ? { builtin: true } : {}),
    instructions,
  };
}

// Strictly whitelists instruction-only preset fields. Never accepts provider addresses, models or credentials.
export function sanitizePreset(raw, { fallbackId = "" } = {}) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const srcInstr = raw.instructions && typeof raw.instructions === "object" && !Array.isArray(raw.instructions) ? raw.instructions : {};
  const instructions = {};
  for (const scope of PRESET_SCOPES) instructions[scope] = clean(srcInstr[scope], 2000);
  const name = clean(raw.name, 80);
  const summary = clean(raw.summary, 240);
  const hasInstruction = PRESET_SCOPES.some((scope) => Boolean(instructions[scope]));
  if (!name && !hasInstruction) return null;
  const id = slugId(raw.id || name, fallbackId || "preset-" + Date.now().toString(36));
  return { id, name: name || id, summary, instructions };
}

function collectStrippedKeys(raw, prefix = "") {
  const dropped = [];
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return dropped;
  for (const key of Object.keys(raw)) {
    if (!prefix) {
      if (!PRESET_TOP_KEYS.has(key)) dropped.push(key);
      else if (key === "instructions" && raw.instructions && typeof raw.instructions === "object" && !Array.isArray(raw.instructions)) {
        for (const sub of Object.keys(raw.instructions)) {
          if (!PRESET_SCOPE_SET.has(sub)) dropped.push("instructions." + sub);
        }
      }
    }
  }
  return dropped;
}

function writePresetStore(next, storage) {
  const store = getStorage(storage);
  if (!store) return false;
  try {
    store.setItem(PRESETS_STORE, JSON.stringify({
      version: 1,
      activeId: next.activeId,
      custom: next.custom.map((preset) => ({
        id: preset.id,
        name: preset.name,
        summary: preset.summary,
        instructions: Object.fromEntries(PRESET_SCOPES.map((s) => [s, clean(preset.instructions?.[s], 2000)])),
      })),
    }));
    return true;
  } catch (_) {
    return false;
  }
}

export function presetState(storage) {
  const store = getStorage(storage);
  let saved = {};
  if (store) {
    try {
      saved = JSON.parse(store.getItem(PRESETS_STORE) || "{}") || {};
    } catch (_) {}
  }
  const seenIds = new Set(BUILTIN_PRESETS.map((p) => p.id));
  const custom = [];
  for (const row of Array.isArray(saved.custom) ? saved.custom : []) {
    const cleanRow = sanitizePreset(row);
    if (!cleanRow || seenIds.has(cleanRow.id)) continue;
    seenIds.add(cleanRow.id);
    custom.push(cleanRow);
    if (custom.length >= CUSTOM_PRESET_LIMIT) break;
  }
  const all = [...BUILTIN_PRESETS.map(clonePreset), ...custom];
  const activeId = all.some((p) => p.id === saved.activeId) ? saved.activeId : BUILTIN_PRESETS[0].id;
  return { activeId, custom };
}

export function listPresets(storage) {
  const { custom } = presetState(storage);
  return [...BUILTIN_PRESETS.map(clonePreset), ...custom.map(clonePreset)];
}

export function activePreset(storage) {
  const state = presetState(storage);
  const all = [...BUILTIN_PRESETS.map(clonePreset), ...state.custom.map(clonePreset)];
  return all.find((p) => p.id === state.activeId) || clonePreset(BUILTIN_PRESETS[0]);
}

export function setActivePreset(id, storage) {
  const state = presetState(storage);
  const valid = BUILTIN_PRESETS.some((p) => p.id === id) || state.custom.some((p) => p.id === id);
  const activeId = valid ? id : BUILTIN_PRESETS[0].id;
  writePresetStore({ ...state, activeId }, storage);
  return activeId;
}

function uniqueCustomId(base, existingIds) {
  let candidate = slugId(base, "preset");
  if (isBuiltinId(candidate) || existingIds.has(candidate)) {
    const stem = isBuiltinId(candidate) ? candidate + "-custom" : candidate;
    candidate = stem;
    let n = 2;
    while (isBuiltinId(candidate) || existingIds.has(candidate)) {
      candidate = stem.slice(0, 58) + "-" + n;
      n += 1;
    }
  }
  return candidate;
}

export function saveCustomPreset(draft, { activate = true, storage } = {}) {
  const sanitized = sanitizePreset(draft);
  if (!sanitized || !sanitized.name) throw new Error("Give the preset a name first.");
  const state = presetState(storage);
  const existingIndex = state.custom.findIndex((p) => p.id === sanitized.id);
  let saved;
  if (existingIndex >= 0 && !isBuiltinId(sanitized.id)) {
    saved = sanitized;
    state.custom[existingIndex] = saved;
  } else {
    if (state.custom.length >= CUSTOM_PRESET_LIMIT) {
      throw new Error("Up to " + CUSTOM_PRESET_LIMIT + " custom presets can be saved in this browser. Delete one first.");
    }
    const used = new Set(state.custom.map((p) => p.id));
    const id = isBuiltinId(sanitized.id) || used.has(sanitized.id) ? uniqueCustomId(sanitized.id || sanitized.name, used) : sanitized.id;
    saved = { ...sanitized, id };
    state.custom.push(saved);
  }
  const activeId = activate ? saved.id : state.activeId;
  writePresetStore({ activeId, custom: state.custom }, storage);
  return clonePreset(saved);
}

export function deleteCustomPreset(id, storage) {
  if (isBuiltinId(id)) throw new Error("Built-in presets cannot be deleted.");
  const state = presetState(storage);
  const nextCustom = state.custom.filter((p) => p.id !== id);
  if (nextCustom.length === state.custom.length) return false;
  const activeId = state.activeId === id ? BUILTIN_PRESETS[0].id : state.activeId;
  writePresetStore({ activeId, custom: nextCustom }, storage);
  return true;
}

// Shareable export payload: instructions only, strictly omitting provider configs and all credentials.
export function exportPresets(ids = null, storage) {
  const all = listPresets(storage);
  const chosen = Array.isArray(ids) && ids.length
    ? all.filter((p) => ids.includes(p.id))
    : all.filter((p) => !p.builtin);
  const list = chosen.length ? chosen : [activePreset(storage)];
  return {
    format: PRESET_FORMAT,
    version: 1,
    presets: list.map((preset) => ({
      id: preset.id,
      name: preset.name,
      summary: preset.summary,
      instructions: Object.fromEntries(PRESET_SCOPES.map((s) => [s, clean(preset.instructions?.[s], 2000)])),
    })),
  };
}

// Import shareable instruction presets without modifying provider settings or credentials.
export function importPresets(input, { activate = true, storage } = {}) {
  let parsed;
  if (typeof input === "string") {
    try {
      parsed = JSON.parse(input);
    } catch (_) {
      throw new Error("That preset file is not valid JSON.");
    }
  } else {
    parsed = input;
  }
  if (!parsed || typeof parsed !== "object") throw new Error("Expected a preset JSON object or bundle.");
  const strippedKeys = [];
  let rows;
  if (Array.isArray(parsed)) {
    rows = parsed;
  } else if (Array.isArray(parsed.presets)) {
    for (const key of Object.keys(parsed)) {
      if (!["format", "version", "presets"].includes(key)) strippedKeys.push(key);
    }
    rows = parsed.presets;
  } else {
    rows = [parsed];
  }
  const state = presetState(storage);
  const imported = [];
  for (const raw of rows) {
    strippedKeys.push(...collectStrippedKeys(raw));
    const sanitized = sanitizePreset(raw);
    if (!sanitized) continue;
    const existingIndex = !isBuiltinId(sanitized.id) ? state.custom.findIndex((p) => p.id === sanitized.id) : -1;
    let stored;
    if (existingIndex >= 0) {
      stored = sanitized;
      state.custom[existingIndex] = stored;
    } else {
      if (state.custom.length >= CUSTOM_PRESET_LIMIT) break;
      const used = new Set(state.custom.map((p) => p.id));
      const id = isBuiltinId(sanitized.id) || used.has(sanitized.id) ? uniqueCustomId(sanitized.id || sanitized.name, used) : sanitized.id;
      stored = { ...sanitized, id };
      state.custom.push(stored);
    }
    imported.push(clonePreset(stored));
  }
  if (!imported.length) throw new Error("No valid instruction presets were found in that file.");
  const activeId = activate ? imported[0].id : state.activeId;
  writePresetStore({ activeId, custom: state.custom }, storage);
  return { imported, activeId, strippedKeys: [...new Set(strippedKeys)] };
}

export function instructionBlock(preset, role = "shared") {
  if (!preset || typeof preset !== "object") return "";
  const instr = preset.instructions || {};
  const parts = [];
  const shared = clean(instr.shared, 2000);
  const scoped = role && role !== "shared" ? clean(instr[role], 2000) : "";
  if (shared) parts.push(shared);
  if (scoped) parts.push(scoped);
  return parts.join("\n\n");
}

export function buildSystemPrompt(baseRules, role, preset) {
  const chosen = preset === undefined ? activePreset() : preset;
  const block = instructionBlock(chosen, role);
  if (!block) return baseRules;
  const label = clean(chosen?.name, 80);
  return baseRules
    + "\n\nDirector preset instructions" + (label ? " (" + label + ")" : "")
    + " — follow these while keeping the required output format and MiniMax H3 rules above:\n"
    + block;
}

function about(project) {
  const lines = [
    "Format: " + (project.format || "16:9"),
    "Language people speak: " + (project.language || "English"),
  ];
  if (clean(project.style)) lines.push("Look, added to every shot by the editor: " + clean(project.style, 1500));
  const cast = (project.cast || []).filter((person) => clean(person.name));
  if (cast.length) {
    lines.push("Cast:");
    for (const person of cast) {
      const kind = person.file || person.refmod ? (person.voice ? "appears and has a voice" : "appears") : "a voice only, never seen";
      lines.push("- @" + clean(person.name, 80) + " (" + kind + ")" + (clean(person.description) ? ": " + clean(person.description, 600) : ""));
    }
  } else lines.push("Cast: none. Describe people in words.");
  return lines.join("\n");
}

// The list of the pictures that go with a message, in the order they are attached.
function picturesNote(pictures) {
  if (!pictures.length) return "";
  return "\n\nPictures with this message, in order:\n" + pictures.map((picture, index) => (index + 1) + ". " + clean(picture.label, 200)).join("\n") + "\n\n";
}

const shotOf = (clip) => Object.fromEntries(FIELDS.map((key) => [key, clean(clip[key])]));

function fieldsFrom(value, seconds) {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("The model did not answer in the form asked for. Try again, or another model.");
  const made = {};
  for (const key of FIELDS) made[key] = clean(value[key]);
  if (!made.action) throw new Error("The model left What happens empty. Try again, or another model.");
  if (seconds) {
    const wanted = Number(value.seconds);
    made.seconds = Number.isFinite(wanted) ? Math.max(LIMITS.seconds[0], Math.min(LIMITS.seconds[1], Math.round(wanted * 2) / 2)) : seconds;
  }
  return made;
}

// One clip written again. before and after are the clips on either side of it in the cut, when there are any.
export async function rewrite({ project, clip, before = null, after = null, directions = "", pictures = [], preset }, given = settings()) {
  const parts = [about(project) + picturesNote(pictures), ""];
  if (before && clean(before.action)) parts.push("The shot before this one: " + clean(before.action, 1200), "");
  if (after && clean(after.action)) parts.push("The shot after this one: " + clean(after.action, 1200), "");
  parts.push(
    "The shot runs " + (Number(clip.seconds) || 5) + " seconds.",
    clean(clip.action) || clean(clip.dialogue) ? "The shot as it is now:\n" + JSON.stringify(shotOf(clip), null, 1) : "The shot is empty. Write it.",
    "",
    clean(directions) ? "What to change: " + clean(directions, 2000) : "Make it a stronger H3 shot. Keep what it is about, who is in it and what is said.",
    "",
    'Answer with one JSON object with exactly these keys: "action", "camera", "speaker", "dialogue", "sound", "music". Use "" for a field that stays empty.',
  );
  return fieldsFrom(parseJson(await ask(given, buildSystemPrompt(RULES, "enhancer", preset), parts.join("\n"), pictures)), 0);
}

// The shots of a video, from a description of it.
export async function writeShots({ project, brief, count, seconds, pictures = [], existingShots = [], placement = "end", preset }, given = settings()) {
  const shots = Math.max(LIMITS.shots[0], Math.min(LIMITS.shots[1], Math.round(Number(count)) || 4));
  const each = Math.max(LIMITS.seconds[0], Math.min(LIMITS.seconds[1], Number(seconds) || 5));
  const parts = [about(project) + picturesNote(pictures), ""];
  const contextShots = (Array.isArray(existingShots) ? existingShots : [])
    .filter((shot) => shot && (clean(shot.name) || clean(shot.action)))
    .slice(0, 12);
  if (contextShots.length) {
    parts.push("Existing timeline shots (for continuity — do not rewrite them, write only the new shots):");
    for (const [index, shot] of contextShots.entries()) {
      const label = clean(shot.name, 60) || "Shot " + (index + 1);
      const dur = Number(shot.seconds) ? " (" + Number(shot.seconds) + "s)" : "";
      const cam = clean(shot.camera, 100) ? " [" + clean(shot.camera, 100) + "]" : "";
      const body = clean(shot.action, 240) || clean(shot.dialogue, 160) || "(empty)";
      parts.push((index + 1) + ". " + label + dur + cam + ": " + body);
    }
    parts.push(
      placement === "after"
        ? "The new shots will be inserted right after the selected shot on the timeline."
        : "The new shots will be appended at the end of the timeline.",
      "",
    );
  }
  parts.push(
    "Write a video of " + shots + (shots === 1 ? " shot" : " shots") + ", each about " + each + " seconds, between " + LIMITS.seconds[0] + " and " + LIMITS.seconds[1] + ".",
    "Each shot is rendered by itself and knows nothing of the others. So each one describes its people and its place in full, in the same words every time, and never says \"the same\", \"again\" or \"as before\". Change the framing from one shot to the next.",
    "", "The video: " + clean(brief, 4000), "",
    'Answer with one JSON array of ' + shots + ' objects, each with exactly these keys: "name" (two or three words), "seconds" (a number), "action", "camera", "speaker", "dialogue", "sound", "music". Use "" for a field that stays empty.',
  );
  let rows = parseJson(await ask(given, buildSystemPrompt(RULES, "planner", preset), parts.join("\n"), pictures));
  if (rows && !Array.isArray(rows) && Array.isArray(rows.shots)) rows = rows.shots;
  if (!Array.isArray(rows) || !rows.length) throw new Error("The model did not answer with a list of shots. Try again, or another model.");
  return rows.slice(0, LIMITS.shots[1]).map((row, index) => ({ name: clean(row?.name, 60) || "Shot " + (index + 1), ...fieldsFrom(row, each) }));
}

const ANALYSIS_RULES = `You are a concise film director reviewing a frame and shot for MiniMax H3 video generation.

Review the attached frame(s), shot fields, neighboring shots, and any timeline check findings.
Give direct, concrete directing feedback focused on visual clarity, framing, continuity, lighting, pacing, and MiniMax H3 prompt craft.

Rules:
- Ground observations in what is actually in the shot fields, timeline checks, and attached pictures. Do not invent unseen defects.
- Keep bullet items short (one concrete sentence each, at most 4 items per list).
- Write "rewriteDirections" as a concise, actionable instruction string ready to paste into a shot rewrite.
- Answer with JSON only, with no words before or after it.`;

function cleanList(value, limit = 6) {
  if (!Array.isArray(value)) return typeof value === "string" && clean(value, 400) ? [clean(value, 400)] : [];
  return value.map((item) => clean(item, 400)).filter(Boolean).slice(0, limit);
}

function analysisFrom(value) {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new Error("The model did not answer with a shot analysis. Try again, or another model.");
  }
  const summary = clean(value.summary, 1200);
  if (!summary) throw new Error("The model left the analysis summary empty. Try again, or another model.");
  return {
    summary,
    strengths: cleanList(value.strengths, 5),
    issues: cleanList(value.issues, 6),
    suggestions: cleanList(value.suggestions, 6),
    rewriteDirections: clean(value.rewriteDirections || value.rewrite_directions || value.directions, 1500),
  };
}

// Analyze the current frame and/or selected shot with neighboring context and timeline checks.
export async function analyzeShot(
  { project, clip = null, before = null, after = null, findings = [], focus = "", frameTime = "", pictures = [], preset },
  given = settings(),
) {
  const hasClip = Boolean(clip && (clean(clip.name) || clean(clip.action) || clean(clip.dialogue)));
  const hasFindings = Array.isArray(findings) && findings.length > 0;
  if (!hasClip && !pictures.length && !hasFindings && !clean(focus)) {
    throw new Error("Select a clip, pause on a rendered frame, or enter a question to analyze.");
  }
  const parts = [about(project || {}) + picturesNote(pictures), ""];
  if (clean(frameTime, 40)) parts.push("Playhead timecode: " + clean(frameTime, 40), "");
  if (clip) {
    parts.push(
      "Selected shot: " + (clean(clip.name, 80) || "Untitled") + " (" + (Number(clip.seconds) || 5) + " s)",
      clean(clip.action) || clean(clip.dialogue) ? JSON.stringify(shotOf(clip), null, 1) : "The shot has no written prompt yet.",
      "",
    );
  }
  if (before && clean(before.action)) parts.push("Shot before: " + clean(before.action, 800), "");
  if (after && clean(after.action)) parts.push("Shot after: " + clean(after.action, 800), "");
  if (hasFindings) {
    parts.push("Timeline checks findings:");
    for (const row of findings.slice(0, 8)) {
      const sev = row.sev === "bad" ? "[FIX]" : "[CHECK]";
      parts.push("- " + sev + " " + clean(row.title, 160) + (clean(row.detail, 240) ? " — " + clean(row.detail, 240) : ""));
    }
    parts.push("");
  }
  parts.push(
    clean(focus)
      ? "Director focus: " + clean(focus, 1200)
      : "Review framing, continuity, pacing, and H3 prompt specificity, and suggest concrete improvements.",
    "",
    'Answer with one JSON object with exactly these keys: "summary" (string), "strengths" (string[]), "issues" (string[]), "suggestions" (string[]), "rewriteDirections" (string).',
  );
  return analysisFrom(parseJson(await ask(given, buildSystemPrompt(ANALYSIS_RULES, "analyzer", preset), parts.join("\n"), pictures)));
}

const CAST_DESCRIPTION_RULES = `You write concise visual cast descriptions for MiniMax H3 video generation.
Your output is inserted directly into prompts like "<Subject 1> is <description> in <Image 1>."

Rules:
- Describe ONLY the subject's enduring visual identity visible across the attached reference pictures: subject type (person, creature, product, or place), approximate age and build, facial features, skin tone/material, hair/texture, distinctive details, clothing, colors, and accessories.
- Synthesize consistent details across all attached angles (front, side, back, close-up, full-body).
- Write ONE compact, concrete English noun phrase or single flowing description (about 35 to 75 words).
- Do NOT mention camera framing, pose, facial expression of a single photo, lighting, or background setting unless the cast member itself is a place.
- Do NOT include the subject's name, introductory phrases ("This image shows", "A photo of"), quotes, bullet lists, or markdown.
- Reply with the plain description text only.`;

export function cleanCastDescription(text) {
  let out = String(text ?? "").replace(/<think>[\s\S]*?<\/think>/gi, "").trim();
  out = out.replace(/^```(?:\w+)?\s*|\s*```$/g, "").trim();
  out = out.replace(/^["'“”]+|["'“”]+$/g, "").trim();
  out = out.replace(/^(?:description|subject)\s*:\s*/i, "").trim();
  out = out.replace(/\s*\n+\s*/g, " ").replace(/\s{2,}/g, " ").trim();
  return out.slice(0, 1500);
}

// Write a cast member's visual description from their reference pictures.
export async function describeCast({ person, project = null, pictures = [], preset }, given = settings()) {
  if (!pictures.length) throw new Error("Add at least one reference picture before describing.");
  const parts = [];
  if (project && clean(project.style)) parts.push("Project look (do not repeat camera/lighting style, focus on the subject): " + clean(project.style, 400));
  if (person && clean(person.name)) parts.push("Cast member label (do not include this name in the output): " + clean(person.name, 80));
  parts.push(picturesNote(pictures).trim());
  parts.push("Write the visual description of this cast member from these reference pictures.");
  const raw = await ask(given, buildSystemPrompt(CAST_DESCRIPTION_RULES, "enhancer", preset), parts.filter(Boolean).join("\n\n"), pictures, { requirePictures: true });
  const text = cleanCastDescription(raw);
  if (!text) throw new Error("The model answered with an empty description. Try again, or another model.");
  return text;
}
