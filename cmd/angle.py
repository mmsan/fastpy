### 三角函数 (图)
# [arg]: sin | cos | tan


from utils.chart_process import show_chart
from utils.optional_dependencies import optional_module_attribute as _optional_module_attribute


__all__ = ['f', 'np', 'plt', 'main']

_OPTIONAL_MODULES = {'np': 'numpy', 'plt': 'matplotlib.pyplot'}
# Match ordinary imports when importlib.reload reuses the module namespace.
for _alias in _OPTIONAL_MODULES:
    globals().pop(_alias, None)


def __dir__():
    return sorted(set(globals()) | set(_OPTIONAL_MODULES))


def __getattr__(name):
    if name == 'f':
        import f
        return f
    return _optional_module_attribute(globals(), _OPTIONAL_MODULES, name,
                                     'requirements-charts.txt', '三角函数图')


def main(arg):
    """Validate dependencies before starting a standalone chart window."""
    for alias in _OPTIONAL_MODULES:
        __getattr__(alias)
    names = (arg or '').lower().replace('|', ' ').replace(',', ' ').split()
    if any(name not in ('sin', 'cos', 'tan') for name in names):
        import f
        f.error('请输入 sin、cos 或 tan', isShow=True)
        return
    show_chart(__file__, names)


def _draw(arg):
    """Render the chart on the GUI thread."""
    # x = np.arange(0, 2 * np.pi, 0.01)
    x = np.linspace(-np.pi, np.pi, 256, endpoint=True)

    plt.figure(num='三角函数 [autoClose]')

    # 放大
    plt.xlim(x.min() * 1.5, x.max() * 1.5)
    plt.ylim(-1.5, 1.5)

    # 刻度
    plt.xticks([-np.pi, -np.pi / 2, 0, np.pi / 2, np.pi],
               [r'$-\pi$', r'$-\pi/2$', r'$0$', r'$\pi/2$', r'$\pi$'])
    plt.yticks([-1, 0, 1])

    # 坐标系
    ax = plt.gca()
    ax.spines['right'].set_color('none')
    ax.spines['top'].set_color('none')
    ax.xaxis.set_ticks_position('bottom')
    ax.spines['bottom'].set_position(('data', 0))
    ax.yaxis.set_ticks_position('left')
    ax.spines['left'].set_position(('data', 0))

    if not arg:
        y = np.sin(x)
        y2 = np.cos(x)
        plt.plot(x, y, label=r'$y=sin(x)$')
        plt.plot(x, y2, label=r'$y=cos(x)$')

        # 值
        t = 2 * np.pi / 3  # 设定点x轴值

        # 点
        plt.scatter([t, ], [np.sin(t), ], 50, color='b')
        plt.scatter([t, ], [np.cos(t), ], 50, color='r')

        # 竖线
        plt.plot([t, t], [0, np.sin(t)], linewidth=2.5, linestyle="--")
        plt.plot([t, t], [0, np.cos(t)], linewidth=2.5, linestyle="--")

        plt.annotate(r'$\sin(\frac{2\pi}{3})=\frac{\sqrt{3}}{2}$',
                     xy=(t, np.sin(t)),  # 点的位置
                     xycoords='data',  # 注释文字的偏移量
                     xytext=(50, 50),  # 文字离点的横纵距离
                     textcoords='offset points',
                     fontsize=13,  # 注释的大小
                     # 箭头指向的弯曲度
                     arrowprops=dict(arrowstyle="->", connectionstyle="arc3,rad=.2"))
        plt.annotate(r'$\cos(\frac{2\pi}{3})=-\frac{1}{2}$',
                     xy=(t, np.cos(t)),
                     xycoords='data',
                     xytext=(-50, -50),
                     textcoords='offset points',
                     fontsize=13,
                     arrowprops=dict(arrowstyle="->", connectionstyle="arc3,rad=.2"))
    else:
        functions = {'sin': np.sin, 'cos': np.cos, 'tan': np.tan}
        for key in arg:
            plt.plot(x, functions[key](x), label=f'$y={key}(x)$')

    plt.legend(loc='upper left')
    plt.show()
