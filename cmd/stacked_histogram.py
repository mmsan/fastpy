### 堆叠 直方图 柱状图

import warnings


from pathlib import Path
from utils.chart_process import show_chart
from utils.optional_dependencies import optional_module_attribute as _optional_module_attribute


__all__ = ['np', 'pd', 'plt', 'warnings', 'main']

_OPTIONAL_MODULES = {'np': 'numpy', 'pd': 'pandas', 'plt': 'matplotlib.pyplot'}
# Match ordinary imports when importlib.reload reuses the module namespace.
for _alias in _OPTIONAL_MODULES:
    globals().pop(_alias, None)


def __dir__():
    return sorted(set(globals()) | set(_OPTIONAL_MODULES))


def __getattr__(name):
    return _optional_module_attribute(globals(), _OPTIONAL_MODULES, name,
                                     'requirements-charts.txt', '堆叠直方图')


def main(arg):
    """Validate dependencies before starting a standalone chart window."""
    for alias in _OPTIONAL_MODULES:
        __getattr__(alias)
    show_chart(__file__, arg)


def _draw(arg):
    """Render the chart on the GUI thread."""
    # Import Data
    df = pd.read_csv(Path(__file__).with_name('mpg_ggplot2.csv'))

    # Prepare data
    x_var = 'displ'
    groupby_var = 'class'
    df_agg = df.loc[:, [x_var, groupby_var]].groupby(groupby_var)
    vals = [df[x_var].values.tolist() for i, df in df_agg]

    # Draw
    plt.figure(num='堆叠 直方图 柱状图 [autoClose]', figsize=(16,9), dpi= 80)
    colors = [plt.cm.Spectral(i/float(len(vals)-1)) for i in range(len(vals))]
    n, bins, patches = plt.hist(vals, 30, stacked=True, density=False, color=colors[:len(vals)])

    # Decoration
    plt.legend({group:col for group, col in zip(np.unique(df[groupby_var]).tolist(), colors[:len(vals)])})
    plt.title(f"Stacked Histogram of ${x_var}$ colored by ${groupby_var}$", fontsize=22)
    plt.xlabel(x_var)
    plt.ylabel("Frequency")
    plt.ylim(0, 25)
    plt.xticks(ticks=bins[::3], labels=[round(b,1) for b in bins[::3]])
    plt.show()
