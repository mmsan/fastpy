import builtins
import f

import pydash as _
import traceback
import sys
import importlib
import time
import io
import os
import re
import tokenize
from utils.script_identity import (
    canonical_script_id, run_with_script_identity,
    run_with_script_context,
)
from utils import local_data as _runtime_local_data
from utils.script_identity import set_script_identity_resolver
from utils.script_identity_host import PythonScriptIdentityResolver, PythonIdentityRpc
from utils.open_service_auth import auth as _runtime_auth
from utils.message_bus import message_bus as _runtime_message_bus

from states import Clipboard

# Make f available during script imports, including nested helper modules.
builtins.f = f


def handle_exception(exc_type, exc_value, exc_traceback):
    '''统一异常处理'''
    errTrace = traceback.format_exception(exc_type, exc_value, exc_traceback)
    # errTrace.reverse()
    err = ''.join(errTrace)

    f.error(err, title='[未处理异常]', isShow=True)


sys.excepthook = handle_exception

# region 初始化


# 状态

e = _runtime_local_data.get("tempDir") or f.tempDir
e = f.re.sub(r'(?P<a>[\'\"])(?P<b>.*)(?P=a)', r'\g<b>', e)  # 去除首位引号
e = e.replace('\\\\', '\\')
f.states.desktop = e

f.states.pyfastPath = f.path.dirname(__file__)

_python_identity_resolver = PythonScriptIdentityResolver(
    f.states.pyfastPath, PythonIdentityRpc(_runtime_message_bus.request_python_identity, _runtime_auth))
set_script_identity_resolver(_python_identity_resolver)


# endregion



# region 监听



maxCmdsCount = 20
clipboardRunsDict = {}



InChannels = f.Channels.InChannels

# region 语音识别


_stopThreadRunning = False



# endregion

def _unique_message_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Ambiguous duplicate message metadata')
        result[key] = value
    return result


def _validate_caller_identity(msg):
    # Caller attribution is diagnostic only; it is never the target script's identity.
    caller = getattr(msg, 'callerIdentity', None)
    if caller is None:
        return
    if hasattr(caller, '__dict__'):
        caller = f.toDict(caller)
    allowed = {'scriptId', 'sourceId', 'entryFile', 'language', 'kind'}
    if not isinstance(caller, dict) or set(caller) - allowed:
        raise ValueError('Invalid caller identity metadata')
    if (caller.get('kind') not in ('script', 'project') or
            caller.get('language') not in ('javascript', 'python', 'csharp') or
            not isinstance(caller.get('entryFile'), str) or
            not caller['entryFile'] or len(caller['entryFile']) > 4096 or '\0' in caller['entryFile']):
        raise ValueError('Invalid caller identity metadata')
    script_id = caller.get('scriptId')
    source_id = caller.get('sourceId')
    if script_id is not None and canonical_script_id(script_id) != script_id:
        raise ValueError('Invalid canonical caller script ID')
    if source_id is not None and (script_id is None or canonical_script_id(source_id) != script_id):
        raise ValueError('Caller source ID does not match its script ID')
    if caller['kind'] == 'project' and script_id is not None:
        raise ValueError('Project caller must not contain a script ID')


def _python_entry_identity(file_path):
    # Discovery reads actual comment metadata and records an original-object snapshot only.
    return _python_identity_resolver.observe_entry(file_path)


def _assert_python_identity_unique(identity):
    _python_identity_resolver.assert_entry(identity)


def _managed_python_entry(file_path, msg, callback, on_error):
    try:
        _validate_caller_identity(msg)
        identity = _python_entry_identity(file_path)
        _assert_python_identity_unique(identity)
    except Exception:
        return run_with_script_context(None, on_error)
    def invoke():
        try:
            return callback()
        except Exception:
            return on_error()
    return run_with_script_identity(identity, invoke)


class HandleMsg:
    @staticmethod
    def runPyCmd(msg):
        '''执行 cmd/*.py'''
        if not msg.file:
            return

        cmdFile = msg.file  # tpye str
        if cmdFile and f.path.exists(cmdFile):
            def on_error():
                for i in range(30):
                    exec(f'if msg.has{i} == False: del msg.has{i}')

                if msg.hasIndex: del msg.hasIndex
                error = f'{traceback.format_exc()}\n\n[cmd]{f.toStr(msg)}'
                f.error(error, title='[未处理异常]', isShow=True)

            def invoke():
                try:
                    cmd = f.import_(cmdFile)
                    importlib.reload(cmd)
                    cmd.f = f
                    cmd._ = _
                    print(cmdFile)
                    cmd.main(msg.arguments)
                except Exception:
                    on_error()

            _managed_python_entry(cmdFile, msg, invoke, on_error)

    @staticmethod
    def context(msg):
        '''弹出fast.exe 的窗口变化'''

        pass

    @staticmethod
    def clipboardRun(msg):
        '''执行剪切板命令'''
        pass

    @staticmethod
    def focusCmdRun(msg):
        '''执行焦点命令'''

        pass

    @staticmethod
    def onInput(msg):
        '''执行如入内容'''
        pass

    @staticmethod
    def clipboardContent(msg):
        '''获取剪切板命令'''
        if not msg.type:
            return

        clip = Clipboard()
        f.to(msg, clip)

        idIndex = 0

        def addRun(cmd, run, filePath):
            '''缓存得到的剪切板命令'''
            global idIndex
            idIndex += 1
            cmd.id = idIndex

            o = f.toObj({})
            o.run = run
            o.cmd = f.toObj({**f.toDict(clip), **f.toDict(cmd)})
            o.filePath = filePath
            clipboardRunsDict[cmd.id] = o

        cmds = []
        cmdsHigh = []
        cmdsLow = []

        _dir = f.path.realpath('clipboard_cmd/' + clip.type)
        if not f.path.exists(_dir):
            return
        for filePath in f.os.listdir(_dir):
            filePath = f.path.join(_dir, filePath)
            if not f.os.path.isdir(filePath) and filePath.endswith('.py'):
                def discover():
                    mod = f.import_(filePath)
                    mod.f = f
                    mod._ = _
                    return (mod, mod.getCmds(clip)) if hasattr(mod, 'getCmds') else None
                found = _managed_python_entry(filePath, msg, discover,
                    lambda: f.error(traceback.format_exc(), title='[Python entry rejected]', isShow=True))
                if not found:
                    continue
                mod, res = found

                # ↑↑↑
                if res and res.cmdsHigh:
                    for cmd in res.cmds:
                        if idIndex > 20:
                            break
                        cmdsHigh.append(cmd)
                        addRun(cmd, mod.run, filePath)

                # ↑↑
                if res and res.cmds:
                    for cmd in res.cmds:
                        if idIndex > 20:
                            break
                        cmds.append(cmd)
                        addRun(cmd, mod.run, filePath)

                # ↑
                if res and res.cmdsLow:
                    for cmd in res.cmds:
                        if idIndex > 20:
                            break
                        cmdsLow.append(cmd)
                        addRun(cmd, mod.run, filePath)

        if f.states.hasPerfectMatch:
            return

        cmds = [*cmdsHigh, *cmds, *cmdsLow]

        if len(cmds) > 0:
            def toFastCmd(cmd):
                o = f.toObj({})
                o.name = cmd.name
                o.id = cmd.id
                o.filePath = clipboardRunsDict.get(cmd.id).filePath
                return o

            cmds = map(toFastCmd, cmds)
            f.db.publish(
                f.Channels.OutChannels.ListenClipboardReturnCmd, f.json.dumps(cmds))

    @staticmethod
    def focusCmdContent(msg):
        '''获取焦点命令'''

        # f.to(msg, f.states.focusWindow)

        f.to(msg.clipboard, f.states.clipboard)

        # todo  ➞ 焦点命令
        pass

    @staticmethod
    def jsToPython(msg):
        '''执行 cmd/*.py'''

        if not msg.pyName:
            f.log(msg, title='funPy 消息中缺少 pyName', isShow=True)
            return

        pyFileName = f'{msg.pyName}.py'
        if msg.pyName.endswith('.py'):
            pyFileName = msg.pyName
        pyFile = f.path.realpath(f.path.join(f.states.pyfastPath, 'api', pyFileName))

        if not f.path.exists(pyFile):
            f.error(msg, title='[py文件不存在]', isShow=True)
            return

        def on_error():
            error = f'{traceback.format_exc()}\n\n[cmd]{f.toStr(msg)}'
            f.error(error, title='[未处理异常]', isShow=True)

        def invoke():
            try:
                cmd = f.import_(pyFile)
                importlib.reload(cmd)
                cmd.f = f
                cmd._ = _
                method = msg.pyMethod or 'main'
                if not isinstance(method, str) or not method.isidentifier():
                    raise ValueError('Python API method must be a single method name')
                res = getattr(cmd, method)(msg.args)
                if res:
                    res = f.toObj(res)
                    res.pyFile = pyFile
                    res.tid = msg.tid
                    f.sendToJs(res)
            except Exception:
                on_error()

        _managed_python_entry(pyFile, msg, invoke, on_error)

    @staticmethod
    def isPyServerStart(msg):
        f.locale = f.normalizeLocale(msg.locale)
        f.db.publish(f.Channels.OutChannels.ListenIsPyServerStartResult, 'true')


    @staticmethod
    def refreshPyServer(msg):
        f.db.publish(f.Channels.OutChannels.ListenIsPyServerStartResult, 'false')
        f.os._exit(0)




def handleMsg(channel, msgStr):
    global isExit
    '''订阅消息 处理'''
    msg = f.toObj({})
    if msgStr:
        msgStr=str(msgStr)
    else:
        msgStr=''

    if msgStr.startswith('{') and msgStr.endswith('}'):
        try:
            msgDic = f.json.loads(msgStr, object_pairs_hook=_unique_message_fields)
            msg = f.toObj(msgDic)
        except:
            pass

    if channel == InChannels.ToStopPyServer:
        if len(msgStr) > 10 and msgStr != stopId:
            f.os._exit(0)
        return


    h = HandleMsg.__dict__.get(channel)
    if not h:
        f.error(f'[订阅未处理] {channel}')
        return

    h(msg)


def __handleMsg(channel, msgStr):
    try:
        handleMsg(channel, msgStr)
    except Exception as e:
        print(e)
        msg = f'{traceback.format_exc()}\n\n[cmd]{f.toStr(f.json.loads(msgStr))}'
        f.error(msg, title=f'[订阅处理异常] {channel}', isShow=True)


def listen():
    '''订阅消息'''
    sub = f.Channels.startSubscribe()
    while True:
        datas = sub.parse_response()
        channel = datas[1]
        msgStr = datas[2]
        if isinstance(msgStr, int):
            continue

        f.Thread(target=__handleMsg, args=(channel, msgStr)).start()


f.Thread(target=lambda: listen()).start()
# endregion

# 保证该服务唯一 运行新服务 关闭老服务13
stopId = f.uuid()
time.sleep(.2)
f.db.publish(f.Channels.InChannels.ToStopPyServer, stopId)

if __name__ == '__main__':
    pass
