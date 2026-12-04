import f




def eval_(script):
  try:
      result = eval(script)
      return {'result': result}
  except Exception as e:
      pass
  
  return {'result': ''}
  
  
