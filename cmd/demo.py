### demo


def main(arg):
    """用全局 f 整理空白并显示结果。"""
    text = f.re.sub(r'\s+', ' ', (arg or '').strip())
    f.show(text or 'Hello, FastPy!')
