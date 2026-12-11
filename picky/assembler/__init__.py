"""Standalone baseline-PIC assembler; no gpasm installation required."""

from .core import assemble, assemble_file
from .model import AssemblyError, AssemblyResult

__all__ = ["assemble", "assemble_file", "AssemblyError", "AssemblyResult"]
