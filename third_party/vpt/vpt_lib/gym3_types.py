"""Minimal stand-in for the four ``gym3.types`` classes VPT's model code uses.

Not part of the OpenAI VPT release: written for rsg-agent (see ../PATCHES.md) because
``gym3`` would downgrade numpy/cffi in our Python 3.14 venv. Only the attributes the VPT
code reads are provided (``DictType.items/keys/values/[]``, ``TensorType.shape/eltype/size/ndim``,
``Discrete.n``). ``rsg.policy_vpt.model_file`` maps ``gym3.types.*`` in the ``.model``
pickles onto these classes and refuses every other global.
"""

from __future__ import annotations


class ValType:
    pass


class Discrete:
    def __init__(self, n: int, dtype_name: str = "int64") -> None:
        self.n = int(n)
        self.dtype_name = dtype_name

    def __repr__(self) -> str:
        return f"Discrete({self.n})"


class Real:
    def __init__(self, dtype_name: str = "float32") -> None:
        self.dtype_name = dtype_name

    def __repr__(self) -> str:
        return "Real()"


class TensorType(ValType):
    def __init__(self, eltype, shape) -> None:
        self.eltype = eltype
        self.shape = tuple(shape)

    @property
    def size(self) -> int:
        n = 1
        for d in self.shape:
            n *= int(d)
        return n

    @property
    def ndim(self) -> int:
        return len(self.shape)

    def __repr__(self) -> str:
        return f"TensorType(shape={self.shape}, eltype={self.eltype!r})"


class DictType(ValType):
    def __init__(self, **name2type) -> None:
        self._n2t = dict(name2type)

    def __getitem__(self, key):
        return self._n2t[key]

    def keys(self):
        return self._n2t.keys()

    def values(self):
        return self._n2t.values()

    def items(self):
        return self._n2t.items()

    def __len__(self) -> int:
        return len(self._n2t)

    def __repr__(self) -> str:
        return f"DictType({self._n2t!r})"
