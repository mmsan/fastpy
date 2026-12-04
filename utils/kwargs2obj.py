class Obj:
    def __init__(self, **kwargs):
        for e in kwargs:
            exec(f'self.{e} = kwargs.get("{e}")')
    def __str__(self):
        return str(self.__dict__)


def kwargs2obj(func):
    '''
    参数转换: 字典 ➞ 对象
    fun(name=xxx) ➞ fun(arg): arg.name
    '''
    def ret_func(*args, **kwargs):
        return func(Obj(**kwargs))
    return ret_func


if __name__ == '__main__':
    @kwargs2obj
    def main(arg):
        locals()
        print(f'{arg.name}')

    main(name='hello')
