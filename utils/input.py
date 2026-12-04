import f

def inputStr(msg):
    e = f.toObj({})
    e.type='input'
    e.content=f"'{msg}'"
    f.db.publish(f.Channels.OutChannels.ListenCmdResult, f.json.dumps(f.toDict(e)))




if __name__ == '__main__':


    f.log('haha')
    f.error('heheeheheh')


