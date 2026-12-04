'''带线性回归最佳拟合线 散点图'''

# !pip install brewer2mpl
import warnings; warnings.filterwarnings(action='once')


from utils.optional_dependencies import optional_module_attribute as _optional_module_attribute


__all__ = ['pd', 'plt', 'warnings', 'main']

_OPTIONAL_MODULES = {'pd': 'pandas', 'plt': 'matplotlib.pyplot'}
# Match ordinary imports when importlib.reload reuses the module namespace.
for _alias in _OPTIONAL_MODULES:
    globals().pop(_alias, None)


def __dir__():
    return sorted(set(globals()) | set(_OPTIONAL_MODULES))


def __getattr__(name):
    return _optional_module_attribute(globals(), _OPTIONAL_MODULES, name,
                                     'requirements-charts.txt', '带线性回归最佳拟合线散点图')


def main(arg):
    for alias in _OPTIONAL_MODULES:
        __getattr__(alias)
    plt.figure(num='带线性回归最佳拟合线的散点图 [autoClose]')
    import warnings; warnings.simplefilter('ignore')

    # Import Data
    df = pd.read_csv("https://raw.githubusercontent.com/selva86/datasets/master/mpg_ggplot2.csv")
    df_select = df.loc[df.cyl.isin([4,8]), :]

    # Plot
    # sns.set_style("white")
    # gridobj = sns.lmplot(x="displ", y="hwy", hue="cyl", data=df_select,
    #                      height=7, aspect=1.6, robust=True, palette='tab10',
    #                      scatter_kws=dict(s=60, linewidths=.7, edgecolors='black'))
    #
    # # Decorations
    # gridobj.set(xlim=(0.5, 7.5), ylim=(0, 50))
    plt.title("Scatterplot with line of best fit grouped by number of cylinders", fontsize=20)
    plt.show()