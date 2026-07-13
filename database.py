import mysql.connector
from mysql.connector import pooling
from config import DB_CONFIG

connection_pool = pooling.MySQLConnectionPool(
    pool_name="mypool",
    pool_size=2,
    pool_reset_session=True,
    host=DB_CONFIG['host'],
    user=DB_CONFIG['user'],
    password=DB_CONFIG['password'],
    database=DB_CONFIG['db'],
    port=DB_CONFIG['port'],
    autocommit=True
)

def get_connection():
    """Get a connection from the pool"""
    try:
        return connection_pool.get_connection()
    except Exception as e:
        print(f"Database connection error: {e}")
        raise
