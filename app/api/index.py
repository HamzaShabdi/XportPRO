import sys
import os

# Add the root directory to the path so Vercel can find your 'app' folder
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.main import app