import f
import pydash as _
from utils.message_bus import message_bus
from utils import local_data
from utils.script_identity import current_script_identity, script_identity_display_id
from utils.script_db_store import ScriptStorageProxy


class LocalDataFacade:
    publish = staticmethod(message_bus.publish)
    # Message transport stays separate from script-owned SQLite keys.
    _storage = ScriptStorageProxy(local_data.database_path)

    def __getattr__(self, name):
        return getattr(self._storage, name)


db = LocalDataFacade()

import io
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf8')  # 使 fast.exe 正常打印


class Channels:
    @staticmethod
    def _log_identity():
        identity = current_script_identity()
        if identity is None or not identity.get('scriptId'):
            return {}
        return {'scriptId': identity['scriptId'], 'sourceId': script_identity_display_id(identity)}

    class InChannels(object):
        '''订阅频道'''
        ToIsPyServerStart = 'isPyServerStart'
        ToRunPyCmd = 'runPyCmd'
        ToContext = 'context'
        ToRefreshPyServer = 'refreshPyServer'
        ToCliipboardContent = 'clipboardContent'
        ToCliipboardRun = 'clipboardRun'
        ToFocusCmdContent = 'focusCmdContent'
        ToFocusCmdRun = 'focusCmdRun'
        ToStopPyServer = 'stopPyServer'
        ToOnInput = 'onInput'
        JsToPython = 'jsToPython'

    class OutChannels:
        '''发布频道'''
        ListenIsPyServerStartResult = 'isPyServerStartResult'
        ListenCmdResult = 'result'
        ListenClipboardReturnCmd = 'clipboardReturntCmd'
        ListenFocusReturnCmd = 'focusReturnCmd'
        ListenReturnOnInput = 'onInputReturn'
        PythonToJs = 'pythonToJs'

    @staticmethod
    def startSubscribe():
        '''开启订阅'''
        channels = f.toDict(Channels.InChannels).values()
        return message_bus.subscription(channels)

    @staticmethod
    def error(msg, title='', isShow=False):
        '''
        错误日志(红色)
        :param msg: 内容
        :param title: 标题
        :param isShow: 是否弹窗显示
        :return:
        '''
        identity = Channels._log_identity()

        if not type(msg) == str:
            _type = f' <{type(msg).__name__}>'
            sepLine = '\n'

        if not isinstance(msg, str):
            msg = f.toStr(msg)

        now = f.datetime.today()
        t = now.strftime('%H:%M:%S')
        if title:
            title = f' {title}'
        msg2 = f"\ue615{title} {t}\n\n{msg}"

        class Msg:
            isLaterDisplay = not isShow
            type = 'log'
            content = msg2.rstrip()

        print(f'\033[31;0m{msg2}\033[0m')
        Channels.sendToFast({**f.toDict(Msg), **identity})

    @staticmethod
    def log(msg, title='', isShow=False):
        '''提示信息'''
        identity = Channels._log_identity()
        _type = ''
        sepLine = '\n\n'
        if not type(msg) == str:
            _type = f' <{type(msg).__name__}>'
            sepLine = '\n'

        if not isinstance(msg, str):
            msg = f.toStr(msg)

        if title:
            title = f'\ue615 {title}{_type}{sepLine}'
        msg2 = f"{title}{msg}"

        class Msg:
            isLaterDisplay = not isShow
            type = 'info'
            content = msg2.rstrip()

        if not isShow:
            print(msg)
        Channels.sendToFast({**f.toDict(Msg), **identity, **({'scriptLog': True} if identity else {})})

    @staticmethod
    def show(*msg, title='', isAutoClose=True, **kwargs):

        '''弹窗提示'''
        if _.size(msg) == 0:
            msg = ''
        else:
            msg = msg[0]

        _type = ''
        if not type(msg) == str:
            _type = f' <{type(msg).__name__}>'

        if not isinstance(msg, str):
            msg = f.toStr(msg)

        if title:
            title = f'{title}{_type}\n'
        isAutoClose_ = isAutoClose
        msg2 = f"{title}{msg}"
        if ':|' in title:
            # msg2 = f.re.sub(r'\n', '\n       ', msg2)
            msg2 = f.re.sub(r'\n', '\n', msg2)

        class Msg:
            isAutoClose = isAutoClose_
            type = 'showMsg'
            content = f.re.sub(r'\r?\n\s*$', '', msg2)

        Channels.sendToFast(Msg)

    @staticmethod
    def sendToFast(msg):
        '''
        msg ➞ fast.exe
        :param msg: cls|obj|dict
        :return:
        '''
        dic = msg
        if hasattr(dic, '__dict__'):
            dic = f.toDict(dic)
        dic = {key: f.resolveI18n(value) for key, value in dic.items()}
        db.publish(Channels.OutChannels.ListenCmdResult, f.json.dumps(dic))


if __name__ == '__main__':
    f.log('haha')
    f.error('heheeheheh')
