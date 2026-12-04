'''程序状态值'''
import f
from utils import local_data


class Clipboard:
    '''剪切板'''

    def __init__(self):
        self.files = None
        self.fromWindow = None  
        self.fromWindowProcess = None  
        self.fromWindowTitle = None  
        # text html
        self.type = None  
        self.content = None 
        # text html 内容 db key (1分钟失效)
        self.__id = None  

    @property
    def id(self):
        return self.__id

    @id.setter
    def id(self, value):
        if not value or self.__id == value:
            return
        self.content = local_data.get(value)
        self.__id = value


class FocusWindow:
    '''焦点窗口'''

    def __init__(self):
        self.title = None
        self.process = None
        # 假如是资源管理器 打开的路径
        self.dir = None
        self.hwnd = None




class States:
    '''程序状态值'''

    def __init__(self):
        # 操作系统桌面路径
        self.desktop = None
        # pyfast 项目根路径
        self.pyfastPath = None
        self.focusWindow = FocusWindow()
        self.clipboard = Clipboard()

        self.__hasPerfectMatchTime = 0


    @property
    def hasPerfectMatch(self):
        '''是否有完美匹配的命令 假如有: fast不弹窗'''
        return f.time.time() - self.__hasPerfectMatchTime < 0.8

    @hasPerfectMatch.setter
    def hasPerfectMatch(self, value):
        '''
        是否有完美匹配的命令 假如有: fast不弹窗
        :param value: True|False
        :return:
        '''
        if value:
            self.__hasPerfectMatchTime = f.time.time()
            f.Channels.sendToFast({
                'type': 'hasPerfectMatch',
            })
        else:
            self.__hasPerfectMatchTime = f.time.timezone


__states = None

def __getStates():
    if __states:
        return __states
    return States()

states = __getStates()

