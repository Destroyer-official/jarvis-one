import sqlite3
import json

def load_config(config_file="config.json"):
    """Load configuration settings from a JSON file."""
    with open(config_file, "r") as f:
        config = json.load(f)
    return config

def init_db(db_path, sql_file="init_db.sql"):
    """Initialize the SQLite database using the provided SQL schema."""
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    with open(sql_file, "r") as f:
        sql = f.read()
    conn.executescript(sql)
    conn.commit()
    return conn

def save_conversation(conn, user_input, assistant_response):
    """Save a conversation record to the database and return the conversation ID."""
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO conversations (user_input, assistant_response) VALUES (?, ?)",
        (user_input, assistant_response)
    )
    conn.commit()
    return cur.lastrowid  # Return the ID of the inserted row

def get_conversation_history(conn, limit=3):
    """Retrieve the most recent conversation history."""
    cur = conn.cursor()
    cur.execute("SELECT * FROM conversations ORDER BY timestamp DESC LIMIT ?", (limit,))
    return cur.fetchall()

def save_user_preference(conn, key, value):
    """Save or update a user preference."""
    cur = conn.cursor()
    cur.execute(
        "INSERT OR REPLACE INTO user_preferences (preference_key, preference_value) VALUES (?, ?)",
        (key, value)
    )
    conn.commit()

def get_user_preference(conn, key):
    """Retrieve a user preference by key."""
    cur = conn.cursor()
    cur.execute("SELECT preference_value FROM user_preferences WHERE preference_key=?", (key,))
    row = cur.fetchone()
    return row[0] if row else None