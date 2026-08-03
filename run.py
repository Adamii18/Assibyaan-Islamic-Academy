from app import app
from waitress import serve

print("Starting server...")
print("Visit: http://127.0.0.1:5000")
serve(app, host='127.0.0.1', port=5000)