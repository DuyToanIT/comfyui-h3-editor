"""Queue Voice Lab speech through the optional ComfyUI OmniVoice nodes."""

LOAD_NODE = "OmniVoiceLoadModel"
TTS_NODE = "OmniVoiceGenerate"
SAVE_NODE = "SaveAudio"
SAVE_ID = "4"
REQUIRED_NODES = (LOAD_NODE, TTS_NODE, SAVE_NODE)


def _text(body, key, limit, required=False):
    value = body.get(key, "")
    if not isinstance(value, str):
        raise ValueError("Voice Lab %s must be text." % key)
    value = value.strip()
    if len(value) > limit or (required and not value):
        raise ValueError("Enter %s with up to %d characters." % (key, limit))
    return value


def graph(body, prefix, seed, reference=None):
    mode = body.get("mode")
    if mode not in ("design", "clone"):
        raise ValueError("Choose Voice Design or Voice Clone.")
    inputs = {
        "model": ["1", 0], "text": _text(body, "text", 600, required=True), "language": "Auto",
        "instruct": "", "ref_text": "", "seed": seed, "num_step": 32, "guidance_scale": 2.0,
        "speed": 1.0, "duration": 0.0, "t_shift": 0.1, "denoise": True, "preprocess_prompt": True,
        "postprocess_output": True, "layer_penalty_factor": 5.0, "position_temperature": 5.0,
        "class_temperature": 0.0, "audio_chunk_duration": 15.0, "audio_chunk_threshold": 30.0,
    }
    result = {
        "1": {"class_type": LOAD_NODE, "inputs": {"download_missing_files": False, "device": "auto", "dtype": "auto"}},
        "2": {"class_type": TTS_NODE, "inputs": inputs},
        SAVE_ID: {"class_type": SAVE_NODE, "inputs": {"audio": ["2", 0], "filename_prefix": prefix}},
    }
    if mode == "design":
        inputs["instruct"] = _text(body, "instruct", 200, required=True)
    else:
        if not reference:
            raise ValueError("Choose an audio recording for Voice Clone.")
        inputs["ref_text"] = _text(body, "transcript", 500, required=True)
        inputs["ref_audio"] = ["3", 0]
        result["3"] = {"class_type": "H3LoadSound", "inputs": {"file": reference, "start": 0.0, "seconds": 30.0}}
    return result
