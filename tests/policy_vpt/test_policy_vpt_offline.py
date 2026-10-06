"""Offline checks for rsg.policy_vpt that need neither torch nor downloaded weights."""

import io
import pickle

import numpy as np
import pytest

from rsg.policy_vpt import fetch
from rsg.policy_vpt.model_file import RestrictedUnpickler
from rsg.policy_vpt.prompts import _NumpyOnlyUnpickler


def test_catalogue_uses_only_official_hosts():
    for a in fetch.ASSETS:
        assert a.url.startswith(fetch.ALLOWED_PREFIXES), a.name
    mineclip = next(a for a in fetch.ASSETS if a.name == "mineclip/attn.pth")
    assert mineclip.md5 == "b5ece9198337cfd117a3bfbd921e56da"


class _Evil:
    def __reduce__(self):
        return (print, ("pwned",))


def test_model_unpickler_refuses_foreign_globals():
    blob = pickle.dumps({"x": _Evil()})
    with pytest.raises(pickle.UnpicklingError):
        RestrictedUnpickler(io.BytesIO(blob)).load()


def test_prompt_unpickler_allows_arrays_only():
    arr = np.arange(512, dtype=np.float32)
    assert np.array_equal(_NumpyOnlyUnpickler(io.BytesIO(pickle.dumps(arr))).load(), arr)
    with pytest.raises(pickle.UnpicklingError):
        _NumpyOnlyUnpickler(io.BytesIO(pickle.dumps(_Evil()))).load()
