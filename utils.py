"""辅助模块：展示函数 print_html。

普通脚本（PyCharm）用纯文本 print，真正的 Jupyter notebook 用 HTML 渲染。
"""

from typing import Any, Optional


def _in_real_notebook() -> bool:
    """只在真正的 Jupyter notebook 里用 HTML；PyCharm 普通 Run 一律 print。"""
    try:
        from IPython import get_ipython

        shell = get_ipython()
        return shell is not None and shell.__class__.__name__ == "ZMQInteractiveShell"
    except Exception:
        return False


_IN_NOTEBOOK = _in_real_notebook()


def print_html(content: Any, title: Optional[str] = None, is_image: bool = False) -> None:
    if not _IN_NOTEBOOK:
        if title:
            print("\n--- %s ---" % title)
        print(content)
        return
    from IPython.display import HTML, display

    if title:
        display(HTML("<h3>%s</h3>" % title))
    display(HTML("<pre>%s</pre>" % content))
