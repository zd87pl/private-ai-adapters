"""Make the tiny model file of the engine tests from the suite's own tiny Llama.

Run in the root of the repository, with the ML stack installed
(``pip install -e '.[ml]'``):

    python tests/data/engine/make_tiny_gguf.py

It builds the tiny Llama exactly as ``tests/conftest.py`` builds it for the ML
tests, writes it as a GGUF file with the few lines below (no converter and no
package of the engine's makers), and writes beside it the row the tests load it
with and what PyTorch says for a few prompts:

    tiny-llama.gguf        the model: 32-bit weights, a vocabulary of 320 tokens
    tiny_row.json          its row: size, SHA-256, markers, layout, ends
    tiny-reference.json    per prompt the template's token ids and PyTorch's
                           greedy continuation, plain and with a penalty on
                           repeated tokens, and the versions that made it

With ``--check`` nothing is written: the script says whether what it would write
now is byte for byte what lies there, and exits with 1 if it is not. Another
PyTorch may train the tiny model to other weights, so the three files are kept
in the repository and are not made when the tests run.
"""

from __future__ import annotations

import hashlib
import json
import struct
import sys
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
COMMAND = "python tests/data/engine/make_tiny_gguf.py"

MODEL_NAME = "tiny-llama.gguf"
ROW_NAME = "tiny_row.json"
REFERENCE_NAME = "tiny-reference.json"

QUESTIONS = (
    "hello",
    "what is the code for the door",
    "who looks after the quick brown fox",
    "the door is brown",
    "one two",
)
MAX_NEW_TOKENS = 12
CONTEXT_TOKENS = 128
# The tiny row asks for no penalty; the reference also holds what one gives.
REPEAT_PENALTY = 1.3

# The kinds of token a GGUF file knows.
NORMAL, UNKNOWN, CONTROL, USER_DEFINED = 1, 2, 3, 4
# One token of each kind that a row has to name. "<pad>" is written as
# user-defined on purpose: the engine finds such a token in plain text even
# with special tokens off, so this file shows the cut of a planted marker on
# the real engine.
KINDS = {"<unk>": UNKNOWN, "<s>": CONTROL, "</s>": CONTROL, "<pad>": USER_DEFINED}

# The types of a value in a GGUF file's header.
U32, I32, F32, BOOL, STRING, ARRAY = 4, 5, 6, 7, 8, 9
PLAIN = {U32: "<I", I32: "<i", F32: "<f", BOOL: "<?"}
ALIGNMENT = 32

LAYER_NAMES = {
    "self_attn.q_proj": "attn_q",
    "self_attn.k_proj": "attn_k",
    "self_attn.v_proj": "attn_v",
    "self_attn.o_proj": "attn_output",
    "mlp.gate_proj": "ffn_gate",
    "mlp.up_proj": "ffn_up",
    "mlp.down_proj": "ffn_down",
    "input_layernorm": "attn_norm",
    "post_attention_layernorm": "ffn_norm",
}


def tiny_llama(folder: Path | None = None) -> tuple[Any, Any, dict[str, Any]]:
    """The suite's tiny Llama, its tokenizer and the tokenizer's own file as an object.

    Without ``folder`` the model is built as ``tests/conftest.py`` builds it;
    with one it is read from a folder that fixture made.
    """
    from transformers import AutoModelForCausalLM, AutoTokenizer

    if folder is None:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from tests import conftest

        with tempfile.TemporaryDirectory() as scratch:
            return tiny_llama(conftest._build_model_dir(Path(scratch), "llama"))
    model = AutoModelForCausalLM.from_pretrained(folder).eval()
    tokenizer = AutoTokenizer.from_pretrained(folder)
    vocabulary = json.loads((folder / "tokenizer.json").read_text(encoding="utf-8"))
    return model, tokenizer, vocabulary


def _text(value: str) -> bytes:
    data = value.encode("utf-8")
    return struct.pack("<Q", len(data)) + data


def _value(kind: int, value: Any) -> bytes:
    if kind == STRING:
        return _text(value)
    if kind == ARRAY:
        of, items = value
        return struct.pack("<IQ", of, len(items)) + b"".join(_value(of, item) for item in items)
    return struct.pack(PLAIN[kind], value)


def _unpermuted(weight: Any, heads: int) -> Any:
    """The query and key rows in the order the engine rotates them in.

    PyTorch's Llama keeps the two halves of every head's rotation apart, the
    engine keeps the pairs together; the engine makers' converter moves the
    rows the same way for this family.
    """
    shape = weight.shape
    return (
        weight.reshape(heads, 2, shape[0] // heads // 2, *shape[1:]).swapaxes(1, 2).reshape(shape)
    )


def gguf_bytes(model: Any, tokenizer: Any, vocabulary: dict[str, Any]) -> bytes:
    """The model as a GGUF file, version 3, every tensor in 32-bit floats."""
    import torch

    if sys.byteorder != "little":
        raise SystemExit("this script writes the file's numbers as the machine holds them")
    config = model.config
    ids = vocabulary["model"]["vocab"]
    tokens = sorted(ids, key=ids.__getitem__)
    if [ids[token] for token in tokens] != list(range(len(tokens))):
        raise SystemExit("the vocabulary's ids are not 0 to n - 1")
    merges = [
        merge if isinstance(merge, str) else " ".join(merge)
        for merge in vocabulary["model"]["merges"]
    ]
    special = {token["content"] for token in vocabulary["added_tokens"] if token.get("special")}
    if special != set(KINDS):
        raise SystemExit(f"the tokenizer's special tokens are {sorted(special)}")
    heads, key_heads = config.num_attention_heads, config.num_key_value_heads
    header = [
        ("general.architecture", STRING, "llama"),
        ("general.name", STRING, "tiny-test-llama"),
        ("general.file_type", U32, 0),
        ("llama.context_length", U32, config.max_position_embeddings),
        ("llama.embedding_length", U32, config.hidden_size),
        ("llama.block_count", U32, config.num_hidden_layers),
        ("llama.feed_forward_length", U32, config.intermediate_size),
        ("llama.attention.head_count", U32, heads),
        ("llama.attention.head_count_kv", U32, key_heads),
        ("llama.attention.layer_norm_rms_epsilon", F32, float(config.rms_norm_eps)),
        ("llama.rope.dimension_count", U32, config.hidden_size // heads),
        ("llama.rope.freq_base", F32, float(getattr(config, "rope_theta", None) or 10000.0)),
        ("llama.vocab_size", U32, len(tokens)),
        ("tokenizer.ggml.model", STRING, "gpt2"),
        ("tokenizer.ggml.pre", STRING, "gpt-2"),
        ("tokenizer.ggml.tokens", ARRAY, (STRING, tokens)),
        ("tokenizer.ggml.token_type", ARRAY, (I32, [KINDS.get(t, NORMAL) for t in tokens])),
        ("tokenizer.ggml.merges", ARRAY, (STRING, merges)),
        ("tokenizer.ggml.bos_token_id", U32, tokenizer.bos_token_id),
        ("tokenizer.ggml.eos_token_id", U32, tokenizer.eos_token_id),
        ("tokenizer.ggml.unknown_token_id", U32, tokenizer.unk_token_id),
        ("tokenizer.ggml.padding_token_id", U32, tokenizer.pad_token_id),
        # The suite gives the model its chat prompts without a start token
        # (wdva._ml.encode_text), and so the model was taught.
        ("tokenizer.ggml.add_bos_token", BOOL, False),
        ("tokenizer.chat_template", STRING, tokenizer.chat_template),
    ]
    state = {name: value.detach().to(torch.float32) for name, value in model.state_dict().items()}
    tensors = [("token_embd.weight", state["model.embed_tokens.weight"])]
    for layer in range(config.num_hidden_layers):
        for theirs, ours in LAYER_NAMES.items():
            weight = state[f"model.layers.{layer}.{theirs}.weight"]
            if ours == "attn_q":
                weight = _unpermuted(weight, heads)
            if ours == "attn_k":
                weight = _unpermuted(weight, key_heads)
            tensors.append((f"blk.{layer}.{ours}.weight", weight))
    tensors.append(("output_norm.weight", state["model.norm.weight"]))
    if "lm_head.weight" in state and not getattr(config, "tie_word_embeddings", False):
        tensors.append(("output.weight", state["lm_head.weight"]))

    head = bytearray(b"GGUF" + struct.pack("<IQQ", 3, len(tensors), len(header)))
    for name, kind, value in header:
        head += _text(name) + struct.pack("<I", kind) + _value(kind, value)
    offset = 0
    blobs = []
    for name, tensor in tensors:
        sizes = tuple(reversed(tensor.shape))  # a GGUF file names the innermost size first
        head += _text(name) + struct.pack("<I", len(sizes))
        head += struct.pack(f"<{len(sizes)}Q", *sizes) + struct.pack("<IQ", 0, offset)
        raw = tensor.contiguous().numpy().tobytes()
        raw += b"\0" * (-len(raw) % ALIGNMENT)
        blobs.append(raw)
        offset += len(raw)
    head += b"\0" * (-len(head) % ALIGNMENT)
    return bytes(head) + b"".join(blobs)


def continuation(model: Any, tokenizer: Any, ids: list[int], penalty: float) -> dict[str, Any]:
    """The tokens PyTorch writes after ``ids`` when the highest score is taken at every step.

    With a penalty other than 1 the score of every token of the prompt and of
    what was written so far is first divided by it, or multiplied when it is
    negative, in 32-bit arithmetic: the rule of the measurement.
    """
    import torch

    written: list[int] = []
    ended = False
    with torch.no_grad():
        while len(written) < MAX_NEW_TOKENS:
            scores = model(torch.tensor([ids + written])).logits[0, -1].to(torch.float32).clone()
            if penalty != 1.0:
                seen = torch.tensor(sorted(set(ids + written)))
                weight = torch.tensor(penalty, dtype=torch.float32)
                held = scores[seen]
                scores[seen] = torch.where(held < 0, held * weight, held / weight)
            token = int(scores.argmax())
            if token == tokenizer.eos_token_id:
                ended = True
                break
            written.append(token)
    return {
        "out_ids": written,
        "text": tokenizer.decode(written, clean_up_tokenization_spaces=False),
        "ended": ended,
    }


def reference(model: Any, tokenizer: Any) -> dict[str, Any]:
    """What PyTorch says: per question the template's ids and the greedy continuation."""
    import tokenizers
    import torch
    import transformers

    cases = []
    for question in QUESTIONS:
        text = tokenizer.apply_chat_template(
            [{"role": "user", "content": question}], tokenize=False, add_generation_prompt=True
        )
        ids = [int(token) for token in tokenizer(text, add_special_tokens=False)["input_ids"]]
        cases.append(
            {
                "question": question,
                "template_text": text,
                "ids": ids,
                **continuation(model, tokenizer, ids, 1.0),
                "penalised": continuation(model, tokenizer, ids, REPEAT_PENALTY),
            }
        )
    return {
        "made_with": {
            "command": COMMAND,
            "python": ".".join(str(part) for part in sys.version_info[:3]),
            "torch": torch.__version__,
            "transformers": transformers.__version__,
            "tokenizers": tokenizers.__version__,
        },
        "tokens": len(tokenizer),
        "template": tokenizer.chat_template,
        "max_new_tokens": MAX_NEW_TOKENS,
        "repeat_penalty": REPEAT_PENALTY,
        "cases": cases,
    }


def row_for(data: bytes, tokenizer: Any) -> dict[str, Any]:
    """The row the tests hand the child with the file: as much of a list's row as it reads."""
    ids = {name: int(tokenizer.convert_tokens_to_ids(name)) for name in KINDS}
    return {
        "id": "tiny-llama",
        "role": "reader",
        "file": {
            "name": MODEL_NAME,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        },
        "tokens": {
            "markers": [[token, name] for name, token in sorted(ids.items(), key=lambda p: p[1])],
            "text": [],
        },
        "prompt": {
            "layout": [
                ["text", "<|user|>\n"],
                ["slot", "user"],
                ["marker", "</s>"],
                ["text", "\n<|assistant|>\n"],
            ],
            "ends": ["</s>"],
        },
        "decoding": {
            "max_new_tokens": MAX_NEW_TOKENS,
            "repeat_penalty": 1.0,
            "context_tokens": CONTEXT_TOKENS,
        },
    }


def as_json(value: dict[str, Any]) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=1) + "\n").encode("utf-8")


def files() -> dict[str, bytes]:
    """The three files as this machine makes them now, by name."""
    import torch

    torch.set_num_threads(1)
    model, tokenizer, vocabulary = tiny_llama()
    data = gguf_bytes(model, tokenizer, vocabulary)
    return {
        MODEL_NAME: data,
        ROW_NAME: as_json(row_for(data, tokenizer)),
        REFERENCE_NAME: as_json(reference(model, tokenizer)),
    }


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments not in ([], ["--check"]):
        print(f"usage: {COMMAND} [--check]", file=sys.stderr)
        return 2
    made = files()
    same = True
    for name, data in made.items():
        path = HERE / name
        digest = hashlib.sha256(data).hexdigest()
        if arguments:
            there = path.read_bytes() if path.is_file() else None
            same = same and there == data
            print(f"{name}: {'the same' if there == data else 'DIFFERENT'} ({len(data)} bytes)")
        else:
            path.write_bytes(data)
            print(f"wrote {name}: {len(data)} bytes, SHA-256 {digest}")
    for case in json.loads(made[REFERENCE_NAME])["cases"]:
        print(f"  PyTorch: {case['question']!r} -> {case['text']!r}")
    return 0 if same else 1


if __name__ == "__main__":
    raise SystemExit(main())
