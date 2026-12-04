'''饼图'''
# arg: xx10 yy20 ...
#      xx 10 yy 20 ...
#      xx yy 10 20 ...
import f




from utils.optional_dependencies import optional_module_attribute as _optional_module_attribute


__all__ = ['f', 'plt', 'main']

_OPTIONAL_MODULES = {'plt': 'matplotlib.pyplot'}
# Match ordinary imports when importlib.reload reuses the module namespace.
for _alias in _OPTIONAL_MODULES:
    globals().pop(_alias, None)


def __dir__():
    return sorted(set(globals()) | set(_OPTIONAL_MODULES))


def __getattr__(name):
    return _optional_module_attribute(globals(), _OPTIONAL_MODULES, name,
                                     'requirements-charts.txt', '饼图')


def main(arg):
    for alias in _OPTIONAL_MODULES:
        __getattr__(alias)
    plt.figure(num='饼图 [autoClose]')
    plt.rcParams['font.sans-serif']=['SimHei'] #正常显示中文

    if not arg:
        f.error('参数不能为空', isShow=True)
        return
    else:
        keys = []

        def replaceFun(match):
            keys.append(f.re.sub(r'(^[\'"]|[\'"]$)', '', match.group(0)))
            return ' '
        arg = f.re.sub(r'(\b[A-Za-z\u4e00-\u9fa5]+|[\'"].+?[\'"])', replaceFun, arg)
        values = f.re.findall(r'(?<![\'"][(\-)?\d+(\.\d+)?])[(\-)?\d+(\.\d+)?]+\b', arg)
        labels = keys
        sizes = []

        i = 0
        for e in values:
            if '.' in e:
                sizes.append(float(e))
            else:
                sizes.append(int(e))
            if len(sizes)>len(labels):
                i+=1
                labels.append(f'未知{i}')

        if len(labels)>len(sizes):
            for i in range(len(labels)-len(sizes)):
                sizes.append(0)

        maxV = max(sizes)
        explode = []
        for e in sizes:
            if e == maxV:
                explode.append(0.1)
            else:
                explode.append(0)

        plt.pie(sizes,
                labels=labels,
                explode=tuple(explode),
                autopct='%1.1f%%',
                shadow=False,
                startangle=150)

        plt.show()




    plt.show()