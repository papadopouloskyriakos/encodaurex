"""Clock, framing and immutable file creation."""
import json
FS=48000
GUARD=5760
PREFIX=11520

def write(path, data):
    with path.open('x') as f:
        json.dump(data, f, indent=2, allow_nan=False)
        f.write('\n')
