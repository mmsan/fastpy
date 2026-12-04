'''柱状图'''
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
                                     'requirements-charts.txt', '柱状图')


def main(arg):
  for alias in _OPTIONAL_MODULES:
    __getattr__(alias)
  plt.figure(num='柱状图 [autoClose]')
  plt.rcParams['font.sans-serif'] = ['SimHei']  # 正常显示中文
  
  if not arg:
    f.error('参数不能为空', isShow=True)
    return
    
  keys = []
  
  def replaceFun(match):
    keys.append(f.re.sub(r'(^[\'"]|[\'"]$)', '', match.group(0)))
    return ' '
  
  arg = f.re.sub(r'(\b[A-Za-z\u4e00-\u9fa5]+|[\'"].+?[\'"])', replaceFun, arg)
  values = f.re.findall(r'(?<![\'"][(\-)?\d+(\.\d+)?])[(\-)?\d+(\.\d+)?]+\b', arg)
  
  x = keys
  y = []
  
  i = 0
  for e in values:
    if '.' in e:
      y.append(float(e))
    else:
      y.append(int(e))
    if len(y) > len(x):
      i += 1
      x.append(f'未知{i}')
  
  if len(x) > len(y):
    for i in range(len(x) - len(y)):
      y.append(0)
  
  plt.bar(x, y)
  for x, y in zip(x, y):  # zip指把x，y结合为一个整体，一次可以读取一个x和一个y
    plt.text(x, y, y, ha='center', va='bottom')  # 指字体在中间和柱最顶的顶部
  
  plt.show()
