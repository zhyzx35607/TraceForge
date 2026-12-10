"""共享的简体中文命令行帮助格式。"""

from __future__ import annotations

import argparse
from typing import ClassVar


class _ChineseHelpFormatter(argparse.HelpFormatter):
    _section_titles: ClassVar[dict[str, str]] = {
        "positional arguments": "位置参数",
        "optional arguments": "选项",
        "options": "选项",
    }

    def start_section(self, heading: str) -> None:
        super().start_section(self._section_titles.get(heading, heading))


class ChineseArgumentParser(argparse.ArgumentParser):
    """为 TraceForge CLI 统一显示中文分组标题和默认帮助说明。"""

    def __init__(self, *args, **kwargs) -> None:
        kwargs.setdefault("formatter_class", _ChineseHelpFormatter)
        super().__init__(*args, **kwargs)
        for action in self._actions:
            if isinstance(action, argparse._HelpAction):
                action.help = "显示此帮助信息并退出"

    def format_usage(self) -> str:
        return super().format_usage().replace("usage:", "用法:", 1)

    def format_help(self) -> str:
        return super().format_help().replace("usage:", "用法:", 1)
