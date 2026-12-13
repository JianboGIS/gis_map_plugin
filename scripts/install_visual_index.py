"""Install the hash-pinned optional SqueezeNet weights for local GISMap searches."""
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

from gismap_mcp.visual_index import DIGEST, NAME, model_file


URL = (
    "https://media.githubusercontent.com/media/onnx/models/main/validated/vision/classification/squeezenet/model/"
    + NAME
)


def install():
    dest = model_file()
    if dest.exists():
        if sha256(dest.read_bytes()).hexdigest() != DIGEST:
            raise ValueError(
                "Existing model differs. Choose another GISMAP_VISUAL_MODEL path."
            )
        return dest
    with urlopen(URL, timeout=45) as response:
        data = response.read(5_000_000)
    if sha256(data).hexdigest() != DIGEST:
        raise ValueError("Download did not match the pinned model")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=dest.parent, delete=False) as fp:
        fp.write(data)
    Path(fp.name).replace(dest)
    return dest


if __name__ == "__main__":
    print(install())
