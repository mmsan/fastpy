'''常用 方法 | 引用'''
import importlib
import json
import tempfile
import pydash as _

from utils.channel import db, Channels

from utils.kwargs2obj import kwargs2obj

import threading
import random
import sys
from uuid import uuid1
from datetime import datetime

from os import path
import ctypes
import inspect
import re
import traceback
import os
import yaml
import time

from states import states
import utils.input as input

_oldDump = yaml.dump


def _newDump(data, **kwargs):
    kwargs.setdefault('allow_unicode', True)  # 中文
    return _oldDump(data, **kwargs)


yaml.dump = _newDump

log = Channels.log
show = Channels.show
info = Channels.log
error = Channels.error
locale = 'en'


def normalizeLocale(value):
    '''Normalize a locale to one supported by Fast.'''
    value = str(value or '').strip().replace('_', '-')
    if value.lower() == 'zh-cn': return 'zh-CN'
    if value.lower() == 'zh-tw': return 'zh-TW'
    language = value.split('-')[0].lower()
    return language if language in ('en', 'es', 'ja', 'de', 'fr') else 'en'


class I18nText:
    '''Deferred text resolved only at this process's output boundary.'''
    _texts = {}
    _nextId = 0

    def __init__(self, en, zhCN=None, zhTW=None, es=None, ja=None, de=None, fr=None):
        '''Create text: en English; zhCN Simplified Chinese; zhTW Traditional Chinese; es Spanish; ja Japanese; de German; fr French.'''
        type(self)._nextId += 1
        self.id = type(self)._nextId
        self.text = {'en': en, 'zh-CN': zhCN, 'zh-TW': zhTW, 'es': es, 'ja': ja, 'de': de, 'fr': fr}
        type(self)._texts[self.id] = self

    def get(self, value):
        '''Return this text for locale, falling back to English.'''
        return self.text.get(normalizeLocale(value)) or self.text['en'] or ''

    def __str__(self):
        return f'{{{{i18n:{self.id}}}}}'


def resolveI18n(value):
    '''Resolve deferred translation markers in a string.'''
    if not isinstance(value, str): return value
    return re.sub(r'\{\{i18n:(\d+)\}\}', lambda m: I18nText._texts.get(int(m.group(1))).get(locale) if int(m.group(1)) in I18nText._texts else m.group(0), value)


def sleep(secs):
    time.sleep(secs)


uuid = lambda: str(uuid1()).replace('-', '')

curDir = path.realpath(".").replace('\\', '/')


def getRelativePath(filePath):
    arr = re.split(f'[/\\\\](api|cmd|clipboard_cmd)[/\\\\]', filePath)
    return arr[1] + path.sep + arr[2]


def import_(filePath):
    '''
    动态导入.py文件
    :param filePath: .py文件路径
    :param sepPath: .py文件在项目的相对目录 如: clipboard_cmd/
    :return:
    '''
    
    # 路径 ➞ 包名引用
    # d:\v\fastpy\cmd\demo.py ➞ cmd.demo
    filePath = getRelativePath(filePath)
    filePath = filePath.replace('\\', '/')
    filePath = re.sub(r'^.*/bin/python', curDir, filePath)
    filePath = path.relpath(filePath)
    if '..' in filePath:
        raise Exception('不能导入非项目文件')
    filePath = filePath.replace('\\', '.')
    filePath = filePath[0:-3]
    
    return importlib.import_module(filePath)


def cmd(str):
    '''执行命令'''
    return os.popen(str).read()


class Thread(threading.Thread):
    '''
    线程
    + 统一异常处理
    '''
    
    def __init__(self, *args, **kwargs):
        from utils.script_identity import capture_script_context
        super().__init__(*args, **kwargs)
        self._script_context = capture_script_context()

    def run(self):
        from utils.script_identity import run_with_script_context

        def invoke():
            try:
                super(Thread, self).run()
            except SystemExit:
                pass
            except BaseException:
                sys.excepthook(*sys.exc_info())

        return run_with_script_context(self._script_context, invoke)


class Trace:
    def __init__(self, file, fun, line):
        self.file = file
        self.fun = fun
        self.line = line
    
    def __str__(self):
        return f'{self.file}:{self.fun}:{self.line}'


def trace():
    '''调用过程'''
    traces = []
    fr = sys._getframe()
    fr = fr.f_back
    index = 0
    while hasattr(fr, "f_code"):
        co = fr.f_code
        t = Trace(os.path.basename(co.co_filename), co.co_name, fr.f_lineno)
        traces.append(toDict(t))
        fr = fr.f_back
    
    return traces


# region to --------------------------------------------------------
def _addTempProp(dic):
    if isinstance(dic, dict):
        for k, v in dic.items():
            if isinstance(v, dict):
                _addTempProp(v)
        dic['__tempProp__'] = {}


class Obj:
    def __getattr__(self, name):
        return None
    
    def __str__(self):
        return str(self.__dict__)


def toObj(dic):
    '''
    dict ➞ obj
    属性访问: dict.get('xxx') ➞ obj.xxx
    '''
    o = Obj()
    for k, v in dic.items():
        if isinstance(v, dict):
            exec(f'o.{k} = toObj(v)')
        elif isinstance(v, list):
            exec(f'o.{k} = []')
            for e in v:
                if isinstance(e, dict):
                    exec(f'o.{k}.append(toObj(e))')
                else:
                    exec(f'o.{k}.append(e)')
        else:
            exec(f'o.{k} = v')
    
    return o


def toStr(obj):
    '''
    o ➞ yml
    :param o: str, list, dict, set, myObjType
    :return:
    '''
    o = obj
    try:
        o = obj.copy()
    except Exception as e:
        pass
    if hasattr(o, '__dict__'):
        o = toDict(o)
    
    if isinstance(o, tuple):
        return str(o)
    
    if isinstance(o, list):
        if _.some(o, lambda v: isinstance(v, tuple)):
            return str(o)
    
    if isinstance(o, (list, dict, set)):
        if isinstance(o, dict):
            _addTempProp(o)
        try:
            res = yaml.dump(o)
            if isinstance(o, dict):
                res = re.sub(r'\s*__tempProp__: {}*', '', res)
            return res
        except Exception as e:
            return str(obj)
    
    s = str(o)
    if hasattr(o, '__iter__') and re.search(f'^<.+at.+>$', s) != None:
        s += '\n--------------------------------------\n' + toStr(list(o))
    
    return s


def toDict(obj):
    '''
    obj ➞ dict
    '''
    d = {}
    for k, v in obj.__dict__.items():
        if not k.startswith('__'):
            k = re.sub(r'_.+__(?=.+)', '', k)
            if hasattr(v, '__dict__'):
                d[k] = toDict(v)
            else:
                d[k] = v
    
    return d


def to(source, dest):
    '''强转'''
    if not source:
        return
    
    for k, v in dest.__dict__.items():
        if not k.startswith('__'):
            k = k.replace('_Clipboard__', '')  # 兼容 getter setter 属性
            if hasattr(source, k):
                hasDict = eval(f"hasattr(source.{k}, '__dict__')")
                if hasDict:
                    exec(f'to(source.{k}, dest.{k})')
                else:
                    exec(f'dest.{k} = source.{k}')


# endregion

def sendToJs(msg):
    _json = msg
    if not isinstance(msg, str):
        _json = json.dumps(toDict(msg))
    db.publish(Channels.OutChannels.PythonToJs, _json)


# 配置
config = None

with open(path.join(path.normpath(path.dirname(__file__)), 'config.yml'), encoding='utf-8') as file:
    config = toObj(yaml.load(file, Loader=yaml.FullLoader))

tempDir = tempfile.gettempdir()

if __name__ == '__main__':
    pass


# Script-owned, lazy automatic period data. Runtime-internal raw state remains
# in utils.local_data; importing f never creates or opens a script database.
from utils.script_period_data import ScriptPeriodDataStore, local_period_bucket

_script_period_data = ScriptPeriodDataStore(
    store_for_identity=db._storage.store_for_identity,
    bucket_for_period=local_period_bucket,
    on_error=lambda failure, save_state: error(failure),
)


def __getattr__(name):
    if name == 'dataToday':
        return _script_period_data.get('today')
    if name == 'dataWeek':
        return _script_period_data.get('week')
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


flushData = _script_period_data.flush
retryDataSave = _script_period_data.retry
dataSaveState = _script_period_data.state
atomicDataUpdate = _script_period_data.update
