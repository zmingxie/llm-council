"""Configuration for the LLM Council."""

import os
from dotenv import load_dotenv

load_dotenv()

# Netlify AI Gateway. `netlify dev:exec` sets both variables. The gateway routes
# by model name, so its OpenAI-format endpoint serves every provider's models.
GATEWAY_API_KEY = os.getenv("OPENAI_API_KEY")
GATEWAY_BASE_URL = os.getenv("OPENAI_BASE_URL")

# Council members - list of Netlify AI Gateway model names
COUNCIL_MODELS = [
    "gpt-6.3-astra",
    "gemini-4-neon",
    "claude-opus-5-6",
    "grok-4.7",
]

# Chairman model - synthesizes final response
CHAIRMAN_MODEL = "claude-opus-5-6"

# Data directory for conversation storage
DATA_DIR = "data/conversations"
