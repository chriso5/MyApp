#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import subprocess
import os
import zipfile
import threading
import logging
import datetime
import json
from flask import Flask, request, jsonify, send_file
import ffmpeg
import mysql.connector as mariadb
from mysql.connector import pooling
import platform
import psutil
import shutil
import glob
import time
import jwt

try:
    import bcrypt
except ImportError:
    bcrypt = None  # pip install bcrypt for production

# ---------------- CONFIG ----------------
HOST_BASE_PATH = "/120Tb/hololab/meta"
HOST_UPLOAD_PATH = os.path.join(HOST_BASE_PATH, "data")
APK_PATH = os.path.join(HOST_BASE_PATH, "apk")
CONFIG_PATH = os.path.join(HOST_BASE_PATH, "config")
LOG_PATH = os.path.join(HOST_BASE_PATH, "logs")

MAX_UPLOAD_SIZE = 10 * 1024 * 1024 * 1024  # 10 GB
VALID_API_KEY = "#RkopM6T$!ozfVS$"
POST_PROCESS = True
FRAME_RATE = 15  # Fallback frame rate if JSON not available

# -------- AUTH CONFIG (multi‑tenant) --------
# IMPORTANT: change these for production.
JWT_SECRET = "CHANGE_ME_SUPER_SECRET_KEY"
JWT_ALGORITHM = "HS256"

# Default company if none is supplied (for legacy single‑tenant clients)
DEFAULT_COMPANY_ID = "default"

# Very simple in‑memory users map for login (useful for testing without DB).
# Replace with a real DB lookup (e.g. from MySQL) in production.
# Passwords should be bcrypt-hashed; we hash at startup if bcrypt is available.
USERS = {
    "test@company.com": {
        "password": "test123",  # hashed below if bcrypt available
        "company_id": "company_abc",
        "company_name": "Test Company",
    },
}
if bcrypt:
    for k, v in list(USERS.items()):
        p = v.get("password")
        if isinstance(p, str) and not p.startswith("$2"):
            USERS[k] = {**v, "password": bcrypt.hashpw(p.encode("utf-8"), bcrypt.gensalt()).decode()}

# NEW: Batching configuration
BATCH_TIMEOUT = 120  # Wait 2 minutes after last upload before processing batch
BATCH_MIN_FILES = 2  # Minimum files to combine into batch (2+ = batch, 1 = individual)
BATCH_MAX_FILES = 180  # Maximum files per batch - will trigger immediate processing

os.makedirs(HOST_UPLOAD_PATH, exist_ok=True)
os.makedirs(LOG_PATH, exist_ok=True)
os.makedirs(APK_PATH, exist_ok=True)
os.makedirs(CONFIG_PATH, exist_ok=True)

# ---------------- LOGGING ----------------
logger = logging.getLogger("upload_server")
logger.setLevel(logging.DEBUG)
log_file = os.path.join(LOG_PATH, datetime.datetime.now().strftime("%Y-%m-%d") + ".log")
formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')

fh = logging.FileHandler(log_file)
fh.setFormatter(formatter)
ch = logging.StreamHandler()
ch.setLevel(logging.DEBUG)
ch.setFormatter(formatter)

logger.addHandler(fh)
logger.addHandler(ch)

# ----------------- DATABASE CONFIG -----------------
DB_CONFIG = {
    "host": "",
    "user": "",
    "password": "",
    "database": "",
    "port": "", 
}

# Toggle: if False, /auth/login will use the in-memory USERS dict instead of MySQL.
USE_DB_AUTH = False

# ---------------- APP ----------------
app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = MAX_UPLOAD_SIZE

# ---------------- BATCH TRACKING ----------------
# Track uploads by IP to batch them together
upload_batches = {}  # {ip: {'files': [], 'last_upload': timestamp, 'timer': threading.Timer}}
batch_lock = threading.Lock()

# ---------------- FILE COUNTER ----------------
# Track file indices per day to ensure unique filenames
file_counter_lock = threading.Lock()
daily_file_counters = {}  # {date_string: counter}

def get_next_file_index(date_string):
    """Get the next file index for a given date"""
    with file_counter_lock:
        if date_string not in daily_file_counters:
            daily_file_counters[date_string] = 0
        daily_file_counters[date_string] += 1
        return daily_file_counters[date_string]

# ---------------- HELPERS ----------------
def log_info(*args):
    logger.info(" ".join(str(a) for a in args))


def create_token(user_id, company_id):
    """Create a short-lived JWT containing the company ID."""
    now = datetime.datetime.utcnow()
    payload = {
        "sub": user_id,
        "company_id": company_id,
        "iat": now,
        "exp": now + datetime.timedelta(days=7),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_token(token):
    """Decode and validate a JWT, returning its payload."""
    return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])


def verify_password(stored: str, password: str) -> bool:
    """Compare password with stored value (plain or bcrypt hash). Use bcrypt in production."""
    if not stored or not password:
        return False
    if bcrypt and stored.startswith("$2"):
        try:
            return bcrypt.checkpw(password.encode("utf-8"), stored.encode("utf-8"))
        except Exception:
            return False
    return stored == password

def calculate_fps_from_json(frame_dir):
    """
    Calculate actual FPS from Quest 3 JSON timestamps.
    
    Quest 3 captures at variable frame rates (typically 5-7 fps) based on
    system load. The JSON file contains accurate timestamps for each frame.
    This function reads those timestamps to calculate the true capture rate.
    
    Args:
        frame_dir: Directory containing frames and JSON file
        
    Returns:
        float: Actual FPS, or FRAME_RATE (15) as fallback
    """
    # Look for JSON file with hand tracking data
    json_files = glob.glob(os.path.join(frame_dir, "*.json"))
    
    if not json_files:
        log_info(f"WARNING: No JSON file found in {frame_dir}, using default {FRAME_RATE} fps")
        log_info("This may cause video timing mismatch with hand tracking data!")
        return FRAME_RATE
    
    try:
        json_path = json_files[0]
        log_info(f"Reading timestamps from: {os.path.basename(json_path)}")
        
        # Quest 3 JSON format: one frame per line
        with open(json_path, 'r') as f:
            lines = f.readlines()
        
        if len(lines) < 2:
            log_info(f"JSON has only {len(lines)} frame(s), using default fps")
            return FRAME_RATE
        
        # Parse first and last frames to get duration
        first_frame = json.loads(lines[0])
        last_frame = json.loads(lines[-1])
        
        first_timestamp = first_frame['timestamp']
        last_timestamp = last_frame['timestamp']
        duration = last_timestamp - first_timestamp
        
        if duration <= 0:
            log_info(f"Invalid duration {duration}s, using default fps")
            return FRAME_RATE
        
        # Calculate actual FPS
        num_frames = len(lines)
        actual_fps = (num_frames - 1) / duration
        
        log_info(f"? Calculated FPS from JSON: {actual_fps:.2f} fps")
        log_info(f"  ({num_frames} frames over {duration:.2f}s)")
        log_info(f"  First timestamp: {first_timestamp:.3f}s")
        log_info(f"  Last timestamp: {last_timestamp:.3f}s")
        
        # Sanity check - Quest 3 typically records at 5-7 fps
        if actual_fps < 1 or actual_fps > 30:
            log_info(f"WARNING: Calculated FPS {actual_fps:.2f} seems unusual!")
            log_info(f"Using default {FRAME_RATE} fps instead")
            return FRAME_RATE
        
        return actual_fps
        
    except json.JSONDecodeError as e:
        log_info(f"Error parsing JSON: {e}")
        return FRAME_RATE
    except KeyError as e:
        log_info(f"Missing 'timestamp' key in JSON: {e}")
        return FRAME_RATE
    except Exception as e:
        log_info(f"Unexpected error calculating FPS: {e}")
        import traceback
        log_info(traceback.format_exc())
        return FRAME_RATE

def create_mp4_from_frames(frame_dir, output_path):
    """
    Create MP4 from PNG frames using actual FPS from JSON timestamps.
    
    This ensures the video duration matches the actual Quest 3 capture duration,
    which is critical for synchronizing with hand tracking data.
    
    Args:
        frame_dir: Directory containing frame_*.png files and JSON
        output_path: Output MP4 file path
    """
    # Calculate actual FPS from JSON instead of using hardcoded value
    actual_fps = calculate_fps_from_json(frame_dir)
    
    pattern = os.path.join(frame_dir, "frame_%06d.png")
    
    log_info(f"Creating MP4 from frames at {actual_fps:.2f} fps...")
    
    try:
        ffmpeg.input(pattern, framerate=actual_fps).output(
            output_path, vcodec='libx264', pix_fmt='yuv420p', crf=23
        ).run(overwrite_output=True, capture_stdout=True, capture_stderr=True)
        
        # Verify the created video
        if os.path.exists(output_path):
            file_size = os.path.getsize(output_path) / (1024 * 1024)  # MB
            log_info(f"? MP4 created successfully: {output_path}")
            log_info(f"  Size: {file_size:.2f} MB")
            log_info(f"  FPS: {actual_fps:.2f}")
        else:
            log_info(f"ERROR: MP4 file not created at {output_path}")
            
    except ffmpeg.Error as e:
        log_info(f"FFmpeg error creating MP4: {e.stderr.decode() if e.stderr else str(e)}")
        raise
    except Exception as e:
        log_info(f"Error creating MP4: {e}")
        raise

def unzip_file(zip_path, extract_to):
    with zipfile.ZipFile(zip_path, 'r') as z:
        z.extractall(extract_to)
    log_info(f"Unzipped {zip_path} -> {extract_to}")

def combine_frame_directories(source_dirs, combined_dir, dated_folder, preserve_json=True):
    """Combine frames from multiple directories into one, renumbering sequentially."""
    os.makedirs(combined_dir, exist_ok=True)
    frame_counter = 0
    json_data_list = []
    fps_values = []
    
    for source_dir in sorted(source_dirs):
        frames = sorted(glob.glob(os.path.join(source_dir, "*.png")))
        for frame_path in frames:
            new_frame_name = f"frame_{frame_counter:06d}.png"
            new_frame_path = os.path.join(combined_dir, new_frame_name)
            shutil.copy2(frame_path, new_frame_path)
            frame_counter += 1
        
        # Calculate FPS for this recording
        source_fps = calculate_fps_from_json(source_dir)
        fps_values.append(source_fps)
        
        # Collect and save JSON data (HandLogger writes one JSON object per line, not a single array)
        if preserve_json:
            jsons = glob.glob(os.path.join(source_dir, "*.json"))
            for json_path in jsons:
                try:
                    with open(json_path, 'r') as f:
                        lines = [line.strip() for line in f.readlines() if line.strip()]
                    frames = []
                    for line in lines:
                        try:
                            frames.append(json.loads(line))
                        except json.JSONDecodeError:
                            pass
                    json_content = {
                        'source_file': os.path.basename(json_path),
                        'source_directory': os.path.basename(source_dir),
                        'source_fps': source_fps,
                        'frame_count': len(frames),
                        'frames': frames,
                    }
                    if frames:
                        json_content['first_timestamp'] = frames[0].get('timestamp')
                        json_content['last_timestamp'] = frames[-1].get('timestamp')
                    json_data_list.append(json_content)

                    # Copy individual JSON files to dated folder
                    source_dir_name = os.path.basename(source_dir)
                    json_filename = os.path.basename(json_path)
                    json_dest = os.path.join(dated_folder, f"{source_dir_name}_{json_filename}")
                    shutil.copy2(json_path, json_dest)
                    log_info(f"Preserved individual JSON file: {json_dest}")
                except Exception as e:
                    log_info(f"Error reading JSON {json_path}: {e}")
    
    # Save combined JSON file with FPS information
    if preserve_json and json_data_list:
        combined_json_path = os.path.join(combined_dir, "combined_metadata.json")
        try:
            avg_fps = sum(fps_values) / len(fps_values) if fps_values else FRAME_RATE
            
            with open(combined_json_path, 'w') as f:
                json.dump({
                    'recordings': json_data_list,
                    'total_recordings': len(json_data_list),
                    'total_frames': frame_counter,
                    'combined_timestamp': datetime.datetime.now().isoformat(),
                    'fps_per_recording': fps_values,
                    'average_fps': avg_fps,
                    'note': 'FPS calculated from Quest 3 JSON timestamps'
                }, f, indent=2)
            log_info(f"Combined {len(json_data_list)} JSON files into: {combined_json_path}")
            log_info(f"Average FPS across recordings: {avg_fps:.2f}")
        except Exception as e:
            log_info(f"Error writing combined JSON: {e}")
    
    log_info(f"Combined {frame_counter} frames from {len(source_dirs)} recordings into {combined_dir}")
    return frame_counter

def process_batch(ip_address):
    """Process all files in a batch together"""
    with batch_lock:
        if ip_address not in upload_batches:
            return
        
        batch_info = upload_batches[ip_address]
        files = batch_info['files']
        
        # Cancel timer if it exists
        if batch_info.get('timer'):
            batch_info['timer'].cancel()
        
        num_files = len(files)
        log_info(f"Processing {num_files} file(s) from {ip_address}")
        
        # Process single files individually
        if num_files == 1:
            log_info(f"Single file - processing individually")
            file_info = files[0]
            file_path = file_info['path']
            dated_folder = file_info['dated_folder']
            filename = file_info['filename']
            original_filename = file_info['original_filename']
            del upload_batches[ip_address]
            # Release lock before processing
        
        # Process multiple files as batch
        else:
            log_info(f"Multiple files - processing as batch")
            dated_folder = files[0]['dated_folder']
            # Don't delete from dict yet, do it in finally
        
    # Process outside the lock to avoid blocking other uploads
    try:
        if num_files == 1:
            # Single file processing
            full_post_process_pipeline(file_path, dated_folder, filename, original_filename, 3, 1, None)
        else:
            # Batch processing
            extract_dirs = []
            
            for file_info in files:
                file_path = file_info['path']
                original_filename = file_info['original_filename']
                zip_name = os.path.splitext(original_filename)[0]
                extract_dir = os.path.join(dated_folder, f"temp_extract_{zip_name}_{int(time.time()*1000)}")
                unzip_file(file_path, extract_dir)
                extract_dirs.append(extract_dir)
            
            # Combine all frames into one directory
            combined_frames_dir = os.path.join(dated_folder, f"combined_batch_{int(time.time())}")
            total_frames = combine_frame_directories(extract_dirs, combined_frames_dir, dated_folder, preserve_json=True)
            
            # Create combined MP4
            batch_timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            output_mp4 = os.path.join(dated_folder, f"batch_{batch_timestamp}.mp4")
            
            # Copy combined JSON file BEFORE creating MP4 (in case of errors)
            combined_json = os.path.join(combined_frames_dir, "combined_metadata.json")
            json_dest = os.path.join(dated_folder, f"batch_{batch_timestamp}.json")
            if os.path.exists(combined_json):
                shutil.copy2(combined_json, json_dest)
                log_info(f"Preserved batch JSON file: {json_dest}")
            else:
                log_info(f"Warning: Combined JSON not found at {combined_json}")
            
            # Now create the MP4 (with corrected FPS from JSON)
            create_mp4_from_frames(combined_frames_dir, output_mp4)
            log_info(f"Combined MP4 created with {total_frames} frames: {output_mp4}")
            
            # Process with AI
            compress_avi_to_mp4_and_process_ai(output_mp4, 3, 1, logger, f"batch_{batch_timestamp}")
            
            # Cleanup: delete original ZIPs and temp extraction directories
            for file_info in files:
                file_path = file_info['path']
                if os.path.exists(file_path):
                    os.remove(file_path)
                    log_info(f"Deleted original ZIP: {file_path}")
            
            for extract_dir in extract_dirs:
                if os.path.exists(extract_dir):
                    shutil.rmtree(extract_dir)
            
            if os.path.exists(combined_frames_dir):
                shutil.rmtree(combined_frames_dir)
            
            log_info(f"Batch processing complete for {ip_address}")
            
    except Exception as e:
        log_info(f"Error processing batch for {ip_address}: {e}")
        import traceback
        log_info(traceback.format_exc())
    finally:
        # Clean up batch tracking for multi-file batches
        if num_files > 1:
            with batch_lock:
                if ip_address in upload_batches:
                    del upload_batches[ip_address]

def post_process_upload(file_path, dated_folder, original_filename):
    """Unzip .zip and create .mp4 from extracted frames. Preserves JSON files."""
    try:
        log_info("Post-processing started:", original_filename)
        # Use original filename for extraction directory
        zip_name = os.path.splitext(original_filename)[0]
        extract_dir = os.path.join(dated_folder, zip_name)
        unzip_file(file_path, extract_dir)

        # Check if ZIP contains frame PNGs or videos
        extracted_files = os.listdir(extract_dir)
        pngs = [f for f in extracted_files if f.lower().endswith(".png")]
        videos = [f for f in extracted_files if f.lower().endswith((".mp4", ".avi"))]
        jsons = [f for f in extracted_files if f.lower().endswith(".json")]

        # Copy JSON files to dated folder before processing
        for json_file in jsons:
            json_src = os.path.join(extract_dir, json_file)
            json_dest = os.path.join(dated_folder, f"{zip_name}_{json_file}")
            shutil.copy2(json_src, json_dest)
            log_info(f"Preserved JSON file: {json_dest}")

        if pngs:
            output_mp4 = os.path.join(dated_folder, zip_name + ".mp4")
            create_mp4_from_frames(extract_dir, output_mp4)
            log_info("MP4 successfully generated:", output_mp4)
        elif videos:
            output_mp4 = os.path.join(dated_folder, videos[0])
            log_info("Found existing video in ZIP:", output_mp4)
        else:
            raise FileNotFoundError(f"No frames or video files found in {extract_dir}")

        log_info("Post-processing finished:", original_filename)
        return zip_name  # Return the base name for MP4 path construction
    except Exception as e:
        log_info("Post-processing error:", e)
        import traceback
        log_info(traceback.format_exc())
        raise

def compress_avi_to_mp4_and_process_ai(avi_path, intcamera, intuser, logger, pair_id=None):
    """Call external processing script."""
    try:
        log_info(f"Calling processing with file {avi_path}")
        args = ["python3", "/120Tb/hololab/processing/process.py", str(intcamera), str(avi_path), str(intuser)]
        if pair_id:
            args.append(str(pair_id))
        subprocess.Popen(args)
    except Exception as e:
        log_info(f"Processing error: {e}")

def full_post_process_pipeline(file_path, dated_folder, filename, original_filename, intcamera=3, intuser=1, pair_id=None):
    """Run unzip ? mp4 creation ? AI processing sequentially, then delete ZIP."""
    try:
        # Pass original_filename to post_process_upload
        zip_name = post_process_upload(file_path, dated_folder, original_filename)
        mp4_path = os.path.join(dated_folder, zip_name + ".mp4")

        # Only delete ZIP if MP4 exists
        if os.path.exists(mp4_path) and os.path.exists(file_path):
            os.remove(file_path)
            log_info(f"Deleted original ZIP file: {file_path}")

        compress_avi_to_mp4_and_process_ai(mp4_path, intcamera, intuser, logger, pair_id)
    except Exception as e:
        log_info(f"Full post-process pipeline error: {e}")
        import traceback
        log_info(traceback.format_exc())


def authorized(req):
    """
    Check if the request is authenticated.
    Accepts either:
    - Bearer JWT in Authorization header
    - Legacy X-API-Key matching VALID_API_KEY
    """
    auth_header = req.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header.split(" ", 1)[1]
        try:
            decode_token(token)
            return True
        except jwt.ExpiredSignatureError:
            log_info("Expired JWT in Authorization header")
            return False
        except jwt.InvalidTokenError:
            log_info("Invalid JWT in Authorization header")
            return False

    return req.headers.get("X-API-Key") == VALID_API_KEY


def get_client_ip(req):
    forwarded = req.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return req.remote_addr


def get_company_id_from_request(req):
    """
    Resolve company_id for this request.
    Priority:
      1. company_id from JWT (Authorization: Bearer <token>)
      2. X-Company-Id header (when using API keys per company)
      3. DEFAULT_COMPANY_ID fallback (legacy single-tenant)
    """
    auth_header = req.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header.split(" ", 1)[1]
        try:
            payload = decode_token(token)
            company_id = payload.get("company_id")
            if company_id:
                return company_id
        except jwt.InvalidTokenError as e:
            log_info(f"JWT decode error: {e}")

    header_company = req.headers.get("X-Company-Id")
    if header_company:
        return header_company

    return DEFAULT_COMPANY_ID

# ---------------- DATABASE INIT -----------------
pool = None
if USE_DB_AUTH:
    try:
        pool = pooling.MySQLConnectionPool(pool_name="mypool", pool_size=5, **DB_CONFIG)
        db_connection = pool.get_connection()
        log_info("Database connection successful")
        db_connection.close()
    except Exception as e:
        log_info(f"Failed to get database connection: {e}")
        # If DB auth is requested but the connection fails, it's safer to exit.
        exit(1)

# ---------------- ROUTES ----------------
@app.route("/auth/login", methods=["POST"])
def login():
    """
    Login endpoint.
    If USE_DB_AUTH is True: backed by MySQL.
    If USE_DB_AUTH is False: uses the in-memory USERS dict (for testing).
    Expects JSON: { "username": "...", "password": "..." }.
    Returns a JWT containing company_id.
    """
    data = request.get_json(silent=True) or {}
    username = data.get("username") or data.get("email")
    password = data.get("password")

    if not username or not password:
        return jsonify({"error": "username and password are required"}), 400

    # --- In-memory auth mode (no DB required) ---
    if not USE_DB_AUTH:
        user = USERS.get(username)
        if not user or not verify_password(user.get("password"), password):
            log_info(f"Invalid login for user (in-memory): {username}")
            return jsonify({"error": "Invalid credentials"}), 401

        company_id = user.get("company_id") or DEFAULT_COMPANY_ID
        company_name = user.get("company_name") or company_id

    # --- MySQL-backed auth mode ---
    else:
        try:
            conn = pool.get_connection()
            cursor = conn.cursor(dictionary=True)

            # TODO: adjust table/column names to match your schema.
            # This assumes a table:
            #   users(email VARCHAR, password VARCHAR, company_id VARCHAR, company_name VARCHAR)
            cursor.execute(
                "SELECT email, password, company_id, company_name "
                "FROM users WHERE email = %s",
                (username,),
            )
            row = cursor.fetchone()
        except Exception as e:
            log_info(f"Database error during login for user {username}: {e}")
            return jsonify({"error": "internal error"}), 500
        finally:
            try:
                if cursor:
                    cursor.close()
                if conn:
                    conn.close()
            except Exception:
                pass

        if not row or not verify_password(row.get("password"), password):
            log_info(f"Invalid login for user (DB): {username}")
            return jsonify({"error": "Invalid credentials"}), 401

        company_id = row.get("company_id") or DEFAULT_COMPANY_ID
        company_name = row.get("company_name") or company_id

    token = create_token(username, company_id)

    return jsonify(
        {
            "token": token,
            "companyId": company_id,
            "companyName": company_name,
        }
    )


def validate_and_process_upload(temp_path, original_filename, today_folder, ip, now, company_id):
    """Validate file and add to batch in background thread"""
    try:
        import hashlib
        
        # Verify file has actual content (more than 1KB to filter out empty/corrupt files)
        file_size = os.path.getsize(temp_path)
        if file_size < 1024:  # Less than 1KB is suspicious
            log_info(f"File too small ({file_size} bytes), rejecting: {original_filename}")
            os.remove(temp_path)
            return
        
        # Quick ZIP validation and JSON extraction
        try:
            with zipfile.ZipFile(temp_path, 'r') as z:
                file_list = z.namelist()
                if not file_list:
                    log_info(f"ZIP file is empty (no files inside): {original_filename}")
                    os.remove(temp_path)
                    return
                num_files = len(file_list)
                
                # Extract JSON files immediately for preview/debugging
                json_files = [f for f in file_list if f.lower().endswith('.json')]
                if json_files:
                    base_name = os.path.splitext(original_filename)[0]
                    for json_file in json_files:
                        try:
                            json_data = z.read(json_file)
                            json_filename = os.path.basename(json_file)
                            json_dest = os.path.join(today_folder, f"{base_name}_{json_filename}")
                            with open(json_dest, 'wb') as jf:
                                jf.write(json_data)
                            log_info(f"Extracted JSON immediately: {json_dest}")
                        except Exception as e:
                            log_info(f"Error extracting JSON {json_file}: {e}")
        except zipfile.BadZipFile:
            log_info(f"Invalid ZIP file: {original_filename}")
            os.remove(temp_path)
            return
        
        # Calculate file hash for duplicate detection (chunked to avoid memory issues)
        hash_md5 = hashlib.md5()
        with open(temp_path, 'rb') as f:
            for chunk in iter(lambda: f.read(8192), b""):
                hash_md5.update(chunk)
        file_hash = hash_md5.hexdigest()
        
        # Check if this exact file was already uploaded today
        existing_files = glob.glob(os.path.join(today_folder, "*.zip"))
        for existing_file in existing_files:
            if existing_file == temp_path:
                continue
            try:
                existing_hash = hashlib.md5()
                with open(existing_file, 'rb') as f:
                    for chunk in iter(lambda: f.read(8192), b""):
                        existing_hash.update(chunk)
                if existing_hash.hexdigest() == file_hash:
                    log_info(f"Duplicate file detected (hash: {file_hash}), rejecting: {original_filename}")
                    os.remove(temp_path)
                    return
            except:
                pass  # Skip if we can't read existing file
        
        log_info(f"ZIP validated: {num_files} files, size: {file_size} bytes, hash: {file_hash[:8]}...")
        
        # File is valid, generate final unique filename
        file_index = get_next_file_index(now.strftime("%Y-%m-%d"))
        milliseconds = now.microsecond // 1000
        
        base_name = os.path.splitext(original_filename)[0]
        extension = os.path.splitext(original_filename)[1] or ".zip"
        filename = f"{base_name}_{milliseconds:03d}_{file_index:04d}{extension}"
        
        # Move from temp to final location
        save_path = os.path.join(today_folder, filename)
        shutil.move(temp_path, save_path)
        log_info(f"File validated and saved: {save_path}")
        
        # Add to batch for processing
        if POST_PROCESS:
            with batch_lock:
                # Cancel existing timer if any
                if ip in upload_batches and upload_batches[ip]['timer']:
                    upload_batches[ip]['timer'].cancel()
                
                # Add file to batch
                if ip not in upload_batches:
                    upload_batches[ip] = {'files': [], 'last_upload': time.time(), 'timer': None}
                
                # Store all necessary information about the file
                file_info = {
                    'path': save_path,
                    'dated_folder': today_folder,
                    'filename': filename,
                    'original_filename': original_filename
                }
                upload_batches[ip]['files'].append(file_info)
                upload_batches[ip]['last_upload'] = time.time()
                
                current_batch_size = len(upload_batches[ip]['files'])
                log_info(f"Added to batch for {ip}. Total files in batch: {current_batch_size}")
                
                # Check if we've reached the maximum batch size
                if current_batch_size >= BATCH_MAX_FILES:
                    log_info(f"Batch limit of {BATCH_MAX_FILES} files reached for {ip}. Processing immediately.")
                    # Process immediately in a separate thread
                    threading.Thread(target=process_batch, args=(ip,), daemon=True).start()
                else:
                    # Set new timer to process batch after timeout
                    timer = threading.Timer(BATCH_TIMEOUT, process_batch, args=(ip,))
                    timer.daemon = True
                    timer.start()
                    upload_batches[ip]['timer'] = timer
        
    except Exception as e:
        log_info(f"Error in background validation: {e}")
        import traceback
        log_info(traceback.format_exc())
        if os.path.exists(temp_path):
            os.remove(temp_path)

@app.route("/upload", methods=["POST"])
def upload():
    ip = get_client_ip(request)
    if not authorized(request):
        log_info(f"Unauthorized access attempt from IP: {ip}")
        return "Unauthorized", 401
    company_id = get_company_id_from_request(request)
    log_info(f"Authorized upload from IP: {ip}, company: {company_id}")

    if 'file' not in request.files:
        return "No file part", 400

    file = request.files['file']
    
    # Store original filename for extraction directory naming
    provided_filename = request.args.get("filename")
    if provided_filename:
        original_filename = provided_filename
    else:
        original_filename = file.filename if file.filename else "upload.zip"
    
    # Save to temporary location immediately (fast)
    now = datetime.datetime.now()
    date_string = now.strftime("%Y-%m-%d")
    # Per-company folder structure: data/<company_id>/<date>/
    today_folder = os.path.join(HOST_UPLOAD_PATH, company_id, date_string)
    os.makedirs(today_folder, exist_ok=True)
    
    # Create temporary path
    temp_path = os.path.join(today_folder, f"temp_{now.timestamp()}_{original_filename}")
    file.save(temp_path)
    log_info(f"File received: {original_filename} (validating in background...)")
    
    # Do all validation and processing in background thread
    threading.Thread(
        target=validate_and_process_upload,
        args=(temp_path, original_filename, today_folder, ip, now, company_id),
        daemon=True
    ).start()

    # Return immediately - validation happens in background
    return "Upload accepted", 202

@app.route("/getconfig", methods=["GET"])
def get_config():
    ip = get_client_ip(request)
    if not authorized(request):
        log_info(f"Unauthorized access attempt from IP: {ip}")
        return "Unauthorized", 401

    config_file = os.path.join(CONFIG_PATH, "config.json")
    if not os.path.exists(config_file):
        return "Config not found", 404
    return send_file(config_file, mimetype="application/json")

@app.route("/getapk", methods=["GET"])
def get_apk():
    ip = get_client_ip(request)
    if not authorized(request):
        log_info(f"Unauthorized access attempt from IP: {ip}")
        return "Unauthorized", 401

    try:
        log_info(f"APK_PATH: {APK_PATH}")
        if not os.path.exists(APK_PATH):
            return "APK directory not found", 404

        all_files = os.listdir(APK_PATH)
        apk_files = [f for f in all_files if f.endswith('.apk')]
        if not apk_files:
            return f"No APK found. Files in directory: {all_files}", 404

        apk_file_path = os.path.join(APK_PATH, apk_files[0])
        log_info(f"Serving APK: {apk_file_path}")
        return send_file(apk_file_path, mimetype="application/vnd.android.package-archive", as_attachment=True, download_name=apk_files[0])
    except Exception as e:
        log_info(f"Error in get_apk: {e}")
        return f"Error: {str(e)}", 500

@app.route("/health", methods=["GET"])
def health():
    uptime = (datetime.datetime.now() - start_time).total_seconds() / 60
    disk_usage = os.popen(f"df -h {HOST_UPLOAD_PATH}").read()
    mem = psutil.virtual_memory()
    health_info = {
        "status": "ok",
        "uptime_minutes": uptime,
        "disk": disk_usage,
        "memory_percent": mem.percent,
        "os": platform.platform()
    }
    log_info("Health check:", health_info)
    return jsonify(health_info)

# ---------------- RUN ----------------
start_time = datetime.datetime.now()
if __name__ == "__main__":
    log_info("=" * 60)
    log_info("Quest 3 Upload Server Starting")
    log_info("FPS Calculation: ENABLED (reads from JSON timestamps)")
    log_info("=" * 60)
    app.run(host="0.0.0.0", port=3000, threaded=True, use_reloader=False, debug=False)