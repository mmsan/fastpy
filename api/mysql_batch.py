'''批量执行 sql'''
#



__all__ = ['pymysql', 'run_sql']
# Reload resets this import alias, just like the original top-level import.
globals().pop('pymysql', None)


def __dir__():
    return sorted(set(globals()) | {'pymysql'})


def _load_mysql():
    if 'pymysql' in globals():
        return globals()['pymysql']
    try:
        import pymysql.cursors
    except ModuleNotFoundError as error:
        if error.name != 'pymysql':
            raise
        # Keep this example runnable directly as well as through FastPy.
        from pathlib import Path
        import subprocess
        import sys
        requirements = Path(__file__).resolve().parents[1] / 'requirements-mysql.txt'
        command = subprocess.list2cmdline([sys.executable, '-m', 'pip', 'install', '-r', str(requirements)])
        raise ModuleNotFoundError(
            f'MySQL 批量 SQL 需要可选依赖 pymysql。请在终端运行：{command}。',
            name=error.name,
        ) from error
    globals()['pymysql'] = pymysql
    return pymysql


def __getattr__(name):
    if name == 'pymysql':
        return _load_mysql()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def run_sql(args=None):
    """Accept the bridge's empty payload for this fixed example."""
    if args is not None:
        raise ValueError('run_sql 不接受自定义参数')
    pymysql = _load_mysql()
    # Connect to the database
    connection = pymysql.connect(host='',
                                 user='',
                                 password='',
                                 database='',
                                 cursorclass=pymysql.cursors.DictCursor)
    
    with connection:
        with connection.cursor() as cursor:
            # Create a new record
            sql = "INSERT INTO `user` (`id`,`name`, `age`) VALUES (1, 'example', 18)"
            cursor.execute(sql)
        
        # connection is not autocommit by default. So you must commit to save
        # your changes.
        connection.commit()
    return {"ok": True}




if __name__ == '__main__':
    run_sql()
