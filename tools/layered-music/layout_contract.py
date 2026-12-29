"""Read the installed edition identity used by the modem, controller and end watcher."""
import json
from pathlib import Path


def read_contract(kit):
    value = json.loads((Path(kit)/'contract.json').read_bytes())
    if set(value) != {'edition','frames','groups','profile'} or value['profile'] != 'EA48-L3-X5-v1':
        raise ValueError('Unknown music contract')
    if any(type(value[k]) != int for k in ('edition','frames','groups')):
        raise ValueError('Noninteger music layout')
    groups, frames = value['groups'], value['frames']
    if not (0 < value['edition'] < 2**32 and 0 < frames <= 1800*48000
            and 0 < groups <= 882 and groups % 6 == 0):
        raise ValueError('Invalid edition dimensions')
    return value
