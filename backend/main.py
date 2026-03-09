from flask import Flask, jsonify

app = Flask(__name__)

@app.route("/value/<item_name>")
def get_value(item_name):
    return jsonify({"item": item_name})