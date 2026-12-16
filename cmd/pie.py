### 饼图
# arg: xx10 yy20 ...
#      xx 10 yy 20 ...
#      xx yy 10 20 ...


from utils.chart_process import show_chart, chart_values
from utils.optional_dependencies import optional_module_attribute as _optional_module_attribute


__all__ = ['f', 'plt', 'main']

_OPTIONAL_MODULES = {'plt': 'matplotlib.pyplot'}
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
                                     'requirements-charts.txt', '饼图')


def main(arg):
    """Validate dependencies before starting a standalone chart window."""
    for alias in _OPTIONAL_MODULES:
        __getattr__(alias)
    try:
        labels, values = chart_values(arg)
    except ValueError as error:
        import f
        f.error(str(error), isShow=True)
        return
    if min(values) < 0 or max(values) == 0:
        import f
        f.error('饼图数值不能为负，且至少有一个正数', isShow=True)
        return
    show_chart(__file__, labels, values)


def _draw(labels, values):
    """Render the validated series on the GUI thread."""
    plt.rcParams['font.sans-serif'] = ['SimHei']
    plt.figure(num='饼图 [autoClose]')
    largest = max(values)
    explode = [0.1 if value == largest else 0 for value in values]
    plt.pie(values, labels=labels, explode=explode, autopct='%1.1f%%', startangle=150)
    plt.show()
