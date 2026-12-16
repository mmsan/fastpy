### 带线性回归最佳拟合线 散点图

import warnings


from pathlib import Path
from utils.chart_process import show_chart
from utils.optional_dependencies import optional_module_attribute as _optional_module_attribute


__all__ = ['pd', 'plt', 'warnings', 'main']

_OPTIONAL_MODULES = {'np': 'numpy', 'pd': 'pandas', 'plt': 'matplotlib.pyplot'}
# Match ordinary imports when importlib.reload reuses the module namespace.
for _alias in _OPTIONAL_MODULES:
    globals().pop(_alias, None)


def __dir__():
    return sorted(set(globals()) | set(_OPTIONAL_MODULES))


def __getattr__(name):
    return _optional_module_attribute(globals(), _OPTIONAL_MODULES, name,
                                     'requirements-charts.txt', '带线性回归最佳拟合线散点图')


def main(arg):
    """Validate dependencies before starting a standalone chart window."""
    for alias in _OPTIONAL_MODULES:
        __getattr__(alias)
    show_chart(__file__, arg)


def _draw(arg):
    """Render the chart on the GUI thread."""
    plt.figure(num='带线性回归最佳拟合线的散点图 [autoClose]')
    df = pd.read_csv(Path(__file__).with_name('mpg_ggplot2.csv'))
    for cylinders in (4, 8):
        group = df.loc[df.cyl == cylinders]
        x, y = group.displ, group.hwy
        points = plt.scatter(x, y, label=f'{cylinders} cylinders', alpha=0.7)
        limits = np.array([x.min(), x.max()])
        plt.plot(limits, np.polyval(np.polyfit(x, y, 1), limits), color=points.get_facecolor()[0])
    plt.xlabel('displ')
    plt.ylabel('hwy')
    plt.legend()
    plt.title('Highway mileage by engine displacement')
    plt.show()
