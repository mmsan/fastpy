### 散点图


import warnings


from pathlib import Path
from utils.chart_process import show_chart
from utils.optional_dependencies import optional_module_attribute as _optional_module_attribute


__all__ = ['f', 'np', 'pd', 'plt', 'warnings', 'main']

_OPTIONAL_MODULES = {'np': 'numpy', 'pd': 'pandas', 'plt': 'matplotlib.pyplot'}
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
                                     'requirements-charts.txt', '散点图')


def main(arg):
    """Validate dependencies before starting a standalone chart window."""
    for alias in _OPTIONAL_MODULES:
        __getattr__(alias)
    show_chart(__file__, arg)


def _draw(arg):
    """Render the chart on the GUI thread."""
    # Import dataset
    midwest = pd.read_csv(Path(__file__).with_name('midwest_filter.csv'))

    # Prepare Data
    # Create as many colors as there are unique midwest['category']
    categories = np.unique(midwest['category'])
    colors = [plt.cm.tab10(i/float(len(categories)-1)) for i in range(len(categories))]

    # Draw Plot for Each Category
    plt.figure(num='散点图 [autoClose]', figsize=(16, 10), dpi= 80, facecolor='w', edgecolor='k')

    for i, category in enumerate(categories):
        plt.scatter('area', 'poptotal',
                    data=midwest.loc[midwest.category==category, :],
                    s=20, color=colors[i], label=str(category))

    # Decorations
    plt.gca().set(xlim=(0.0, 0.1), ylim=(0, 90000),
                  xlabel='Area', ylabel='Population')

    plt.xticks(fontsize=12); plt.yticks(fontsize=12)
    plt.title("Scatterplot of Midwest Area vs Population", fontsize=22)
    plt.legend(fontsize=12)
    plt.show()
