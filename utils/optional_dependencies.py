"""Load feature dependencies on demand without installing anything automatically."""
import importlib
from pathlib import Path
import subprocess
import sys


def require_optional(module_name, requirements_file, feature):
    """Import a feature module, explaining only a missing requested package.

    A missing dependency *inside* an installed package, an incompatible binary,
    and other import errors retain their original exception and traceback.
    """
    try:
        return importlib.import_module(module_name)
    except ModuleNotFoundError as error:
        if error.name != module_name.split('.')[0]:
            raise
        requirements = Path(__file__).resolve().parents[1] / requirements_file
        command = subprocess.list2cmdline(
            [sys.executable, '-m', 'pip', 'install', '-r', str(requirements)]
        )
        raise ModuleNotFoundError(
            f'{feature}需要可选依赖 {error.name}。请在终端运行：{command}。'
            '无需使用此功能时，可不安装。',
            name=error.name,
        ) from error


def optional_module_attribute(namespace, aliases, name, requirements_file, feature):
    """Keep existing module aliases available without eager imports or proxies."""
    if name not in aliases:
        raise AttributeError(f"module {namespace['__name__']!r} has no attribute {name!r}")
    if name not in namespace:
        namespace[name] = require_optional(aliases[name], requirements_file, feature)
    return namespace[name]
