"""AI models for the cinematic edit, run locally on the CPU with onnxruntime.

* Depth Anything V2 Small (Apache-2.0, onnx-community/depth-anything-v2-small): monocular relative
  depth for every frame.  It only *measures* the scene; the picture itself is never generated.
* Real-ESRGAN general-x4v3 (BSD-3-Clause, xinntao; fp16 weights from
  mlx-community/Real-ESRGAN-general-x4v3): 4x super-resolution for the punched-in close-ups.
  The ONNX graph is assembled here from the published weights (SRVGGNetCompact, 32 convs, PReLU,
  pixel shuffle + nearest-neighbour skip), blending the regular and the "wdn" (denoise) weights
  with strength s exactly like the reference implementation's `dni`.

Weights are fetched once from the Hugging Face Hub at pinned revisions into build/models/.
"""
import json
import struct
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "build" / "models"

DEPTH = dict(repo="onnx-community/depth-anything-v2-small",
             rev="4472b7362082ad9968fee890ca0f1e5aca36b93d", file="onnx/model.onnx")
ESR = dict(repo="mlx-community/Real-ESRGAN-general-x4v3",
           rev="e9a382fa779f227abf65ad49d4e5b90c1202d683", files=("model.safetensors", "model_wdn.safetensors"))
DEPTH_SIZE = (518, 924)          # model input (w, h): 9:16, multiples of 14 (patch size)
MEAN = np.float32([0.485, 0.456, 0.406])
STD = np.float32([0.229, 0.224, 0.225])


def _download(repo, rev, name, sub):
    from huggingface_hub import hf_hub_download
    return Path(hf_hub_download(repo, name, revision=rev, local_dir=str(MODELS / sub)))


def _session(path, threads):
    import onnxruntime as ort
    so = ort.SessionOptions()
    so.intra_op_num_threads = threads
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    return ort.InferenceSession(str(path), so, providers=["CPUExecutionProvider"])


# ------------------------------------------------------------------------------------- depth
class Depth:
    """Relative inverse depth (disparity; bigger = nearer) of a display-RGB frame."""

    def __init__(self, threads=4):
        path = MODELS / "depth" / DEPTH["file"]
        if not path.exists():
            path = _download(DEPTH["repo"], DEPTH["rev"], DEPTH["file"], "depth")
        self.sess = _session(path, threads)

    def __call__(self, img):
        x = cv2.resize(img, DEPTH_SIZE, interpolation=cv2.INTER_AREA)
        x = (x - MEAN) / STD
        return self.sess.run(None, {"pixel_values": np.ascontiguousarray(x.transpose(2, 0, 1)[None])})[0][0]


# ------------------------------------------------------------------------- super-resolution
def _read_safetensors_fp16(path):
    raw = Path(path).read_bytes()
    n = struct.unpack("<Q", raw[:8])[0]
    head, data = json.loads(raw[8:8 + n]), raw[8 + n:]
    out = {}
    for k, v in head.items():
        if k == "__metadata__":
            continue
        assert v["dtype"] == "F16", v["dtype"]
        a, b = v["data_offsets"]
        out[k] = np.frombuffer(data[a:b], np.float16).reshape(v["shape"]).astype(np.float32)
    return out


def build_esr_onnx(model_st, wdn_st, strength, out_path):
    import onnx
    from onnx import TensorProto, helper, numpy_helper
    a, b = _read_safetensors_fp16(model_st), _read_safetensors_fp16(wdn_st)
    w = {k: strength * a[k] + (1 - strength) * b[k] for k in a}
    nodes, inits, x = [], [], "x"
    for i in range(0, 67, 2):                                  # 34 convs (first, 32 body, last)
        wt = w[f"body.{i}.weight"].transpose(0, 3, 1, 2).copy()    # MLX (O,kh,kw,I) -> ONNX (O,I,kh,kw)
        inits += [numpy_helper.from_array(wt, f"w{i}"), numpy_helper.from_array(w[f"body.{i}.bias"], f"b{i}")]
        nodes.append(helper.make_node("Conv", [x, f"w{i}", f"b{i}"], [f"c{i}"], pads=[1, 1, 1, 1],
                                      kernel_shape=[3, 3]))
        x = f"c{i}"
        if i < 66:
            inits.append(numpy_helper.from_array(w[f"body.{i + 1}.weight"].reshape(-1, 1, 1), f"s{i + 1}"))
            nodes.append(helper.make_node("PRelu", [x, f"s{i + 1}"], [f"p{i + 1}"]))
            x = f"p{i + 1}"
    nodes.append(helper.make_node("DepthToSpace", [x], ["up"], blocksize=4, mode="CRD"))
    inits.append(numpy_helper.from_array(np.array([1, 1, 4, 4], np.float32), "scales"))
    nodes.append(helper.make_node("Resize", ["x", "", "scales"], ["base"], mode="nearest"))
    nodes.append(helper.make_node("Add", ["up", "base"], ["y"]))
    graph = helper.make_graph(nodes, "srvgg_x4", [helper.make_tensor_value_info("x", TensorProto.FLOAT, [1, 3, "h", "w"])],
                              [helper.make_tensor_value_info("y", TensorProto.FLOAT, [1, 3, "H", "W"])], inits)
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
    model.ir_version = 8
    onnx.checker.check_model(model)
    onnx.save(model, str(out_path))


class SuperRes:
    """Real-ESRGAN x4 (display RGB 0..1 in and out)."""

    def __init__(self, strength=0.5, threads=4):
        path = MODELS / "esr" / f"realesr_general_x4v3_dn{strength:.2f}.onnx"
        if not path.exists():
            st = [MODELS / "esr" / f for f in ESR["files"]]
            if not all(p.exists() for p in st):
                st = [_download(ESR["repo"], ESR["rev"], f, "esr") for f in ESR["files"]]
            build_esr_onnx(st[0], st[1], strength, path)
        self.sess = _session(path, threads)

    def __call__(self, img):
        y = self.sess.run(None, {"x": np.ascontiguousarray(img.transpose(2, 0, 1)[None])})[0][0]
        return np.clip(y.transpose(1, 2, 0), 0, 1)
