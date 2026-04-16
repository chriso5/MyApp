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
import jwt
from functools import wraps
import ffmpeg
import mysql.connector
from mysql.connector import pooling, Error
import platform
import psutil
import shutil
import glob
import time

# ---------------- CONFIG ----------------
HOST_BASE_PATH = "./hololab/data"
HOST_UPLOAD_PATH = os.path.join(HOST_BASE_PATH, "data")
APK_PATH = os.path.join(HOST_BASE_PATH, "apk")
CONFIG_PATH = os.path.join(HOST_BASE_PATH, "config")
LOG_PATH = os.path.join(HOST_BASE_PATH, "logs")

MAX_UPLOAD_SIZE = 10 * 1024 * 1024 * 1024  # 10 GB
POST_PROCESS = True
FRAME_RATE = 15  # Fallback frame rate if JSON not available

# Batching configuration
BATCH_TIMEOUT = 120  # Wait 2 minutes after last upload before processing batch
BATCH_MIN_FILES = 2  # Minimum files to combine into batch (2+ = batch, 1 = individual)
BATCH_MAX_FILES = 180  # Maximum files per batch - will trigger immediate processing

os.makedirs(HOST_UPLOAD_PATH, exist_ok=True)
os.makedirs(LOG_PATH, exist_ok=True)
os.makedirs(APK_PATH, exist_ok=True)
os.makedirs(CONFIG_PATH, exist_ok=True)

# ---------------- AUTH CONFIG ----------------
JWT_SECRET = "super_secret_jwt_signature_key_change_in_production"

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
    'host': 'localhost',
    'user': 'root',
    'password': 'TrashTalk', # Make sure this matches your local MariaDB root password
    'database': 'hololab'
}

def get_db_connection():
    try:
        connection = mysql.connector.connect(**DB_CONFIG)
        return connection
    except Error as e:
        log_info(f"Error connecting to MariaDB: {e}")
        return None
        
# ---------------- APP ----------------
app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = MAX_UPLOAD_SIZE

# ---------------- BATCH TRACKING ----------------
upload_batches = {}  # {ip: {'files': [], 'last_upload': timestamp, 'timer': threading.Timer}}
batch_lock = threading.Lock()

# ---------------- FILE COUNTER ----------------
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

def calculate_fps_from_json(frame_dir):
    """Calculate actual FPS from Quest 3 JSON timestamps."""
    json_files = glob.glob(os.path.join(frame_dir, "*.json"))
    
    if not json_files:
        log_info(f"WARNING: No JSON file found in {frame_dir}, using default {FRAME_RATE} fps")
        return FRAME_RATE
    
    try:
        json_path = json_files[0]
        log_info(f"Reading timestamps from: {os.path.basename(json_path)}")
        
        with open(json_path, 'r') as f:
            lines = f.readlines()
        
        if len(lines) < 2:
            return FRAME_RATE
        
        first_frame = json.loads(lines[0])
        last_frame = json.loads(lines[-1])
        
        first_timestamp = first_frame['timestamp']
        last_timestamp = last_frame['timestamp']
        duration = last_timestamp - first_timestamp
        
        if duration <= 0:
            return FRAME_RATE
        
        num_frames = len(lines)
        actual_fps = (num_frames - 1) / duration
        
        if actual_fps < 1 or actual_fps > 30:
            log_info(f"WARNING: Calculated FPS {actual_fps:.2f} seems unusual! Using default {FRAME_RATE} fps")
            return FRAME_RATE
        
        return actual_fps
        
    except Exception as e:
        log_info(f"Error calculating FPS: {e}")
        return FRAME_RATE

def create_mp4_from_frames(frame_dir, output_path):
    """Create MP4 from PNG frames using actual FPS from JSON timestamps."""
    actual_fps = calculate_fps_from_json(frame_dir)
    pattern = os.path.join(frame_dir, "frame_%06d.png")
    
    log_info(f"Creating MP4 from frames at {actual_fps:.2f} fps...")
    
    try:
        ffmpeg.input(pattern, framerate=actual_fps).output(
            output_path, vcodec='libx264', pix_fmt='yuv420p', crf=23
        ).run(overwrite_output=True, capture_stdout=True, capture_stderr=True)
        
        if os.path.exists(output_path):
            file_size = os.path.getsize(output_path) / (1024 * 1024)
            log_info(f"? MP4 created successfully: {output_path} ({file_size:.2f} MB)")
        else:
            log_info(f"ERROR: MP4 file not created at {output_path}")
            
    except ffmpeg.Error as e:
        log_info(f"FFmpeg error creating MP4: {e.stderr.decode() if e.stderr else str(e)}")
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
        
        source_fps = calculate_fps_from_json(source_dir)
        fps_values.append(source_fps)
        
        if preserve_json:
            jsons = glob.glob(os.path.join(source_dir, "*.json"))
            for json_path in jsons:
                try:
                    with open(json_path, 'r') as f:
                        json_content = json.load(f)
                        json_content['source_file'] = os.path.basename(json_path)
                        json_content['source_directory'] = os.path.basename(source_dir)
                        json_content['source_fps'] = source_fps
                        json_data_list.append(json_content)
                    
                    source_dir_name = os.path.basename(source_dir)
                    json_filename = os.path.basename(json_path)
                    json_dest = os.path.join(dated_folder, f"{source_dir_name}_{json_filename}")
                    shutil.copy2(json_path, json_dest)
                except Exception as e:
                    log_info(f"Error reading JSON {json_path}: {e}")
    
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
                    'average_fps': avg_fps
                }, f, indent=2)
        except Exception as e:
            log_info(f"Error writing combined JSON: {e}")
    
    return frame_counter

def process_batch(ip_address):
    """Process all files in a batch together"""
    with batch_lock:
        if ip_address not in upload_batches:
            return
        
        batch_info = upload_batches[ip_address]
        files = batch_info['files']
        
        if batch_info.get('timer'):
            batch_info['timer'].cancel()
        
        num_files = len(files)
        
        if num_files == 1:
            file_info = files[0]
            file_path = file_info['path']
            dated_folder = file_info['dated_folder']
            filename = file_info['filename']
            original_filename = file_info['original_filename']
            del upload_batches[ip_address]
        else:
            dated_folder = files[0]['dated_folder']
        
    try:
        if num_files == 1:
            full_post_process_pipeline(file_path, dated_folder, filename, original_filename, 3, 1, None)
        else:
            extract_dirs = []
            
            for file_info in files:
                file_path = file_info['path']
                original_filename = file_info['original_filename']
                zip_name = os.path.splitext(original_filename)[0]
                extract_dir = os.path.join(dated_folder, f"temp_extract_{zip_name}_{int(time.time()*1000)}")
                unzip_file(file_path, extract_dir)
                extract_dirs.append(extract_dir)
            
            combined_frames_dir = os.path.join(dated_folder, f"combined_batch_{int(time.time())}")
            total_frames = combine_frame_directories(extract_dirs, combined_frames_dir, dated_folder, preserve_json=True)
            
            batch_timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            output_mp4 = os.path.join(dated_folder, f"batch_{batch_timestamp}.mp4")
            
            combined_json = os.path.join(combined_frames_dir, "combined_metadata.json")
            json_dest = os.path.join(dated_folder, f"batch_{batch_timestamp}.json")
            if os.path.exists(combined_json):
                shutil.copy2(combined_json, json_dest)
            
            create_mp4_from_frames(combined_frames_dir, output_mp4)
            compress_avi_to_mp4_and_process_ai(output_mp4, 3, 1, logger, f"batch_{batch_timestamp}")
            
            for file_info in files:
                if os.path.exists(file_info['path']):
                    os.remove(file_info['path'])
            
            for extract_dir in extract_dirs:
                if os.path.exists(extract_dir):
                    shutil.rmtree(extract_dir)
            
            if os.path.exists(combined_frames_dir):
                shutil.rmtree(combined_frames_dir)
            
    except Exception as e:
        log_info(f"Error processing batch for {ip_address}: {e}")
    finally:
        if num_files > 1:
            with batch_lock:
                if ip_address in upload_batches:
                    del upload_batches[ip_address]

def post_process_upload(file_path, dated_folder, original_filename):
    """Unzip .zip and create .mp4 from extracted frames."""
    try:
        zip_name = os.path.splitext(original_filename)[0]
        extract_dir = os.path.join(dated_folder, zip_name)
        unzip_file(file_path, extract_dir)

        extracted_files = os.listdir(extract_dir)
        pngs = [f for f in extracted_files if f.lower().endswith(".png")]
        videos = [f for f in extracted_files if f.lower().endswith((".mp4", ".avi"))]
        jsons = [f for f in extracted_files if f.lower().endswith(".json")]

        for json_file in jsons:
            json_src = os.path.join(extract_dir, json_file)
            json_dest = os.path.join(dated_folder, f"{zip_name}_{json_file}")
            shutil.copy2(json_src, json_dest)

        if pngs:
            output_mp4 = os.path.join(dated_folder, zip_name + ".mp4")
            create_mp4_from_frames(extract_dir, output_mp4)
        elif videos:
            output_mp4 = os.path.join(dated_folder, videos[0])
        else:
            raise FileNotFoundError(f"No frames or video files found in {extract_dir}")

        return zip_name
    except Exception as e:
        log_info("Post-processing error:", e)
        raise

def compress_avi_to_mp4_and_process_ai(avi_path, intcamera, intuser, logger, pair_id=None):
    """Call external processing script."""
    try:
        args = ["python3", "/120Tb/hololab/processing/process.py", str(intcamera), str(avi_path), str(intuser)]
        if pair_id:
            args.append(str(pair_id))
        subprocess.Popen(args)
    except Exception as e:
        log_info(f"Processing error: {e}")

def full_post_process_pipeline(file_path, dated_folder, filename, original_filename, intcamera=3, intuser=1, pair_id=None):
    """Run unzip ? mp4 creation ? AI processing sequentially, then delete ZIP."""
    try:
        zip_name = post_process_upload(file_path, dated_folder, original_filename)
        mp4_path = os.path.join(dated_folder, zip_name + ".mp4")

        if os.path.exists(mp4_path) and os.path.exists(file_path):
            os.remove(file_path)

        compress_avi_to_mp4_and_process_ai(mp4_path, intcamera, intuser, logger, pair_id)
    except Exception as e:
        log_info(f"Full post-process pipeline error: {e}")

def require_jwt(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        auth_header = request.headers.get('Authorization')
        if not auth_header or not auth_header.startswith('Bearer '):
            return jsonify({"error": "Unauthorized"}), 401
        
        token = auth_header.split(' ')[1]
        try:
            payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
            request.tenant_id = payload.get("tenantId")
        except jwt.ExpiredSignatureError:
            return jsonify({"error": "Token expired"}), 401
        except jwt.InvalidTokenError:
            return jsonify({"error": "Invalid token"}), 401
        
        return f(*args, **kwargs)
    return decorated

def get_client_ip(req):
    forwarded = req.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return req.remote_addr

# ---------------- ROUTES ----------------
def validate_and_process_upload(temp_path, original_filename, today_folder, ip, now):
    """Validate file and add to batch in background thread"""
    try:
        import hashlib
        
        file_size = os.path.getsize(temp_path)
        if file_size < 1024:
            os.remove(temp_path)
            return
        
        try:
            with zipfile.ZipFile(temp_path, 'r') as z:
                file_list = z.namelist()
                if not file_list:
                    os.remove(temp_path)
                    return
                
                json_files = [f for f in file_list if f.lower().endswith('.json')]
                if json_files:
                    base_name = os.path.splitext(original_filename)[0]
                    for json_file in json_files:
                        try:
                            json_data = z.read(json_file)
                            json_dest = os.path.join(today_folder, f"{base_name}_{os.path.basename(json_file)}")
                            with open(json_dest, 'wb') as jf:
                                jf.write(json_data)
                        except Exception as e:
                            log_info(f"Error extracting JSON {json_file}: {e}")
        except zipfile.BadZipFile:
            os.remove(temp_path)
            return
        
        hash_md5 = hashlib.md5()
        with open(temp_path, 'rb') as f:
            for chunk in iter(lambda: f.read(8192), b""):
                hash_md5.update(chunk)
        file_hash = hash_md5.hexdigest()
        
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
                    os.remove(temp_path)
                    return
            except:
                pass
        
        file_index = get_next_file_index(now.strftime("%Y-%m-%d"))
        milliseconds = now.microsecond // 1000
        
        base_name = os.path.splitext(original_filename)[0]
        extension = os.path.splitext(original_filename)[1] or ".zip"
        filename = f"{base_name}_{milliseconds:03d}_{file_index:04d}{extension}"
        
        save_path = os.path.join(today_folder, filename)
        shutil.move(temp_path, save_path)
        
        if POST_PROCESS:
            with batch_lock:
                if ip in upload_batches and upload_batches[ip]['timer']:
                    upload_batches[ip]['timer'].cancel()
                
                if ip not in upload_batches:
                    upload_batches[ip] = {'files': [], 'last_upload': time.time(), 'timer': None}
                
                file_info = {
                    'path': save_path,
                    'dated_folder': today_folder,
                    'filename': filename,
                    'original_filename': original_filename
                }
                upload_batches[ip]['files'].append(file_info)
                upload_batches[ip]['last_upload'] = time.time()
                
                if len(upload_batches[ip]['files']) >= BATCH_MAX_FILES:
                    threading.Thread(target=process_batch, args=(ip,), daemon=True).start()
                else:
                    timer = threading.Timer(BATCH_TIMEOUT, process_batch, args=(ip,))
                    timer.daemon = True
                    timer.start()
                    upload_batches[ip]['timer'] = timer
        
    except Exception as e:
        if os.path.exists(temp_path):
            os.remove(temp_path)

@app.route("/auth/login", methods=["POST"])
def login():
    data = request.json or request.form
    username = data.get("username")
    provided_password = data.get("password")

    if not username or not provided_password:
        return jsonify({"error": "Missing credentials"}), 400

    conn = get_db_connection()
    if not conn:
        return jsonify({"error": "Database connection failed"}), 500

    try:
        cursor = conn.cursor(dictionary=True)
        
        query = "SELECT * FROM operators WHERE username = %s AND active = 'Y'"
        cursor.execute(query, (username,))
        operator = cursor.fetchone()

        if operator and operator['password'] == provided_password:
            
            update_query = "UPDATE operators SET lastlogin = NOW() WHERE intoperator = %s"
            cursor.execute(update_query, (operator['intoperator'],))
            conn.commit()

            # intuser becomes the tenant folder ID
            tenant_id = f"company_{operator['intuser']}"

            token = jwt.encode({
                "sub": username,
                "tenantId": tenant_id,
                "exp": datetime.datetime.utcnow() + datetime.timedelta(hours=24) 
            }, JWT_SECRET, algorithm="HS256")
            
            log_info(f"Successful login for {username} (Tenant Folder: {tenant_id})")
            return jsonify({
                "accessToken": token, 
                "expiresIn": 86400,
                "companyId": tenant_id,
                "operatorName": operator['operatorname']
            }), 200
        else:
            log_info(f"Failed login attempt for username: {username}")
            return jsonify({"error": "Invalid credentials or inactive account"}), 401

    except Exception as e:
        log_info(f"Database error: {e}")
        return jsonify({"error": "Internal server error"}), 500
    finally:
        if conn.is_connected():
            cursor.close()
            conn.close()

@app.route("/upload", methods=["POST"])
@require_jwt
def upload():
    ip = get_client_ip(request)
    tenant_id = request.tenant_id
    
    log_info(f"Authorized upload from IP: {ip} into folder: {tenant_id}")

    if 'file' not in request.files:
        return "No file part", 400

    file = request.files['file']
    
    provided_filename = request.args.get("filename")
    if provided_filename:
        original_filename = provided_filename
    else:
        original_filename = file.filename if file.filename else "upload.zip"
    
    now = datetime.datetime.now()
    date_string = now.strftime("%Y-%m-%d")
    
    today_folder = os.path.join(HOST_UPLOAD_PATH, tenant_id, date_string)
    os.makedirs(today_folder, exist_ok=True)
    
    temp_path = os.path.join(today_folder, f"temp_{now.timestamp()}_{original_filename}")
    file.save(temp_path)
    
    threading.Thread(
        target=validate_and_process_upload,
        args=(temp_path, original_filename, today_folder, ip, now),
        daemon=True
    ).start()

    return "Upload accepted", 202

@app.route("/getconfig", methods=["GET"])
@require_jwt
def get_config():
    ip = get_client_ip(request)
    config_file = os.path.join(CONFIG_PATH, "config.json")
    if not os.path.exists(config_file):
        return "Config not found", 404
    return send_file(config_file, mimetype="application/json")

@app.route("/getapk", methods=["GET"])
@require_jwt
def get_apk():
    try:
        if not os.path.exists(APK_PATH):
            return "APK directory not found", 404

        all_files = os.listdir(APK_PATH)
        apk_files = [f for f in all_files if f.endswith('.apk')]
        if not apk_files:
            return f"No APK found. Files in directory: {all_files}", 404

        apk_file_path = os.path.join(APK_PATH, apk_files[0])
        return send_file(apk_file_path, mimetype="application/vnd.android.package-archive", as_attachment=True, download_name=apk_files[0])
    except Exception as e:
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
    return jsonify(health_info)

# ---------------- RUN ----------------
start_time = datetime.datetime.now()
if __name__ == "__main__":
    log_info("=" * 60)
    log_info("Quest 3 Upload Server Starting")
    log_info("FPS Calculation: ENABLED (reads from JSON timestamps)")
    log_info("Database Configured: MariaDB via mysql-connector")
    log_info("=" * 60)
    app.run(host="0.0.0.0", port=3000, threaded=True, use_reloader=False, debug=False)