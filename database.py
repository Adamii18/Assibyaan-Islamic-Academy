import mysql.connector
from config import DB_CONFIG

def get_connection():
    conn = mysql.connector.connect(
        host=DB_CONFIG['host'],
        user=DB_CONFIG['user'],
        password=DB_CONFIG['password'],
        database=DB_CONFIG['db'],
        port=DB_CONFIG['port'],
        connection_timeout=10,
        autocommit=True
    )
    return conn