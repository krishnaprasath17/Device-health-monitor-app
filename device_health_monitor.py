"""
Laptop Device Health Monitor
- Displays battery, CPU, RAM, disk usage, and system temperature (if available)
- Uses psutil and updates every 5 seconds
Run: python device_health_monitor.py
Requires: pip install psutil
"""
from __future__ import annotations
import os
import sys
import time
import platform
import glob
import subprocess
import tempfile
import re
from datetime import datetime, timedelta
import json
import argparse
import math
# HTTP server to serve frontend and API
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
import threading
try:
    import psutil
except ImportError:
    print("psutil is required. Install with: pip install psutil")
    sys.exit(1)
REFRESH_INTERVAL = 5  # seconds

# ------------------- UTILITIES -------------------
def bytes_to_human(n: int) -> str:
    symbols = (('B', 1), ('KB', 1 << 10), ('MB', 1 << 20), ('GB', 1 << 30), ('TB', 1 << 40))
    for name, size in reversed(symbols):
        if n >= size:
            return f"{float(n) / size:.2f} {name}"
    return f"{n} B"

def clear_console() -> None:
    os.system('cls' if os.name == 'nt' else 'clear')

# ------------------- ENHANCED BATTERY CALCULATIONS -------------------
class BatteryTimeCalculator:
    """Calculate accurate battery time based on charge/discharge rates"""
    
    def __init__(self):
        self.history = []
        self.max_history = 10  # Keep last 10 readings (50 seconds)
        self.last_reading = None
        self.avg_discharge_rate = 0
        self.avg_charge_rate = 0
        
    def add_reading(self, percent: float, plugged: bool, timestamp: float):
        """Add a battery reading to history"""
        reading = {
            'percent': percent,
            'plugged': plugged,
            'timestamp': timestamp,
            'time': time.time()
        }
        
        self.history.append(reading)
        
        # Keep only recent history
        if len(self.history) > self.max_history:
            self.history.pop(0)
            
        self.last_reading = reading
        
        # Calculate average rates
        if len(self.history) >= 3:
            self._calculate_rates()
    
    def _calculate_rates(self):
        """Calculate average charge/discharge rates in % per minute"""
        discharge_readings = []
        charge_readings = []
        
        for i in range(1, len(self.history)):
            prev = self.history[i-1]
            curr = self.history[i]
            
            if prev['plugged'] != curr['plugged']:
                continue  # Skip if charging state changed
                
            time_diff = curr['time'] - prev['time']  # in seconds
            percent_diff = curr['percent'] - prev['percent']
            
            if time_diff > 0:
                rate_per_minute = (percent_diff / time_diff) * 60
                
                if rate_per_minute < 0:  # Discharging
                    discharge_readings.append(abs(rate_per_minute))
                elif rate_per_minute > 0:  # Charging
                    charge_readings.append(rate_per_minute)
        
        if discharge_readings:
            self.avg_discharge_rate = sum(discharge_readings) / len(discharge_readings)
        if charge_readings:
            self.avg_charge_rate = sum(charge_readings) / len(charge_readings)
    
    def calculate_time(self, current_percent: float, plugged: bool) -> dict:
        """Calculate time remaining or time to full charge"""
        result = {
            'time_remaining': None,  # for discharging
            'time_to_full': None,    # for charging
            'percent_per_hour': 0,
            'is_accurate': False
        }
        
        if not self.last_reading or len(self.history) < 3:
            return result
        
        if plugged:
            # Charging - calculate time to reach 100%
            if self.avg_charge_rate > 0:
                percent_needed = 100 - current_percent
                if percent_needed > 0:
                    hours = percent_needed / self.avg_charge_rate
                    minutes = (hours * 60) % 60
                    result['time_to_full'] = f"{int(hours)}h {int(minutes)}m"
                    result['percent_per_hour'] = self.avg_charge_rate * 60
                    result['is_accurate'] = True
        else:
            # Discharging - calculate time remaining
            if self.avg_discharge_rate > 0:
                hours = current_percent / self.avg_discharge_rate
                minutes = (hours * 60) % 60
                result['time_remaining'] = f"{int(hours)}h {int(minutes)}m"
                result['percent_per_hour'] = self.avg_discharge_rate * 60
                result['is_accurate'] = True
        
        return result

# Global battery time calculator
battery_calculator = BatteryTimeCalculator()

def get_battery_health_value() -> tuple:
    """Get battery health percentage and cycle count"""
    sys_name = platform.system()
    if sys_name == 'Windows':
        try:
            report_path = os.path.join(tempfile.gettempdir(), "battery_report.html")
            subprocess.run(
                ["powercfg", "/batteryreport", "/output", report_path],
                capture_output=True, text=True, shell=True
            )
            if not os.path.exists(report_path):
                return None, None, None
            
            with open(report_path, "r", encoding="utf-8", errors="ignore") as f:
                html = f.read()
            
            def extract_value(label):
                match = re.search(rf"{label}.*?([\d,]+)\s*mWh", html, re.IGNORECASE | re.DOTALL)
                if match:
                    return int(match.group(1).replace(",", ""))
                return None
            
            design = extract_value("Design Capacity")
            full = extract_value("Full Charge Capacity")
            
            if design and full and design > 0:
                health = (full / design) * 100
                cycles_match = re.search(r"Cycle Count.*?(\d+)", html, re.IGNORECASE)
                cycles = int(cycles_match.group(1)) if cycles_match else None
                
                try:
                    os.remove(report_path)
                except:
                    pass
                
                return health, cycles, full
            
            try:
                os.remove(report_path)
            except:
                pass
            return None, None, None
        except Exception:
            return None, None, None
    elif sys_name == 'Linux':
        try:
            bat_paths = glob.glob('/sys/class/power_supply/BAT*/')
            if not bat_paths:
                return None, None, None
            
            path = bat_paths[0]
            
            # Determine capacity type
            if os.path.exists(os.path.join(path, 'energy_full_design')):
                cap_type = 'energy'
            elif os.path.exists(os.path.join(path, 'charge_full_design')):
                cap_type = 'charge'
            else:
                return None, None, None
            
            design_file = f'{cap_type}_full_design'
            full_file = f'{cap_type}_full'
            
            with open(os.path.join(path, design_file)) as f:
                design = int(f.read().strip())
            with open(os.path.join(path, full_file)) as f:
                full = int(f.read().strip())
            
            if design > 0:
                health = (full / design) * 100
                
                # Try to get cycle count
                cycle_count = None
                cycle_file = os.path.join(path, 'cycle_count')
                if os.path.exists(cycle_file):
                    with open(cycle_file) as f:
                        try:
                            cycle_count = int(f.read().strip())
                        except:
                            cycle_count = None
                
                return health, cycle_count, full
            
            return None, None, None
        except Exception:
            return None, None, None
    else:
        return None, None, None

# ------------------- SYSTEM INFO -------------------
def get_cpu_info() -> str:
    cpu_percent = psutil.cpu_percent(interval=1)
    per_cpu = psutil.cpu_percent(percpu=True)
    freq = psutil.cpu_freq()
    freq_str = f" | Freq: {freq.current:.0f} MHz" if freq and freq.current else ""
    return f"CPU: {cpu_percent:.1f}%{freq_str} | Cores: {len(per_cpu)}"

def get_memory_info() -> str:
    v = psutil.virtual_memory()
    swap = psutil.swap_memory()
    return f"RAM: {v.percent:.1f}% used | Swap: {swap.percent:.1f}% used"

def get_disk_info() -> str:
    lines = []
    for part in psutil.disk_partitions(all=False):
        try:
            d = psutil.disk_usage(part.mountpoint)
            lines.append(f"{part.device}: {d.percent:.1f}% used")
        except:
            continue
    return " | ".join(lines[:3]) if lines else "Disk: N/A"

def get_temperatures() -> str:
    try:
        temps = psutil.sensors_temperatures()
    except AttributeError:
        return "Temperature: N/A (not supported)"
    
    if not temps:
        return "Temperature: N/A"
    
    lines = []
    for name, entries in temps.items():
        for entry in entries:
            if entry.current is None:
                continue
            label = entry.label or name
            lines.append(f"{label}: {entry.current:.1f}°C")
    
    return " | ".join(lines[:2]) if lines else "Temperature: N/A"

# ------------------- BRAND & MODEL -------------------
def get_brand_model() -> str:
    sys_name = platform.system()
    if sys_name == 'Windows':
        try:
            # Try multiple methods for Windows
            methods = [
                # Method 1: WMI
                ['wmic', 'computersystem', 'get', 'manufacturer,model', '/format:list'],
                # Method 2: PowerShell
                ['powershell', '-Command', 'Get-WmiObject Win32_ComputerSystem | Select-Object Manufacturer, Model | ConvertTo-Json']
            ]
            
            for cmd in methods:
                try:
                    res = subprocess.run(cmd, capture_output=True, text=True, check=False, shell=True)
                    out = res.stdout.strip()
                    
                    if 'powershell' in cmd[0] and out:
                        try:
                            import json as json_module
                            data = json_module.loads(out)
                            manuf = data.get('Manufacturer', 'N/A').strip()
                            model = data.get('Model', 'N/A').strip()
                            if manuf != 'N/A' or model != 'N/A':
                                return f"Brand: {manuf} | Model: {model}"
                        except:
                            pass
                    
                    # Parse WMI output
                    manuf = "N/A"
                    model = "N/A"
                    for line in out.splitlines():
                        if '=' in line:
                            k, v = line.split('=', 1)
                            k = k.strip().lower()
                            v = v.strip()
                            if k == 'manufacturer' and v:
                                manuf = v
                            elif k == 'model' and v:
                                model = v
                    if manuf != 'N/A' or model != 'N/A':
                        return f"Brand: {manuf} | Model: {model}"
                except:
                    continue
        except Exception:
            pass
        return f"Brand: Windows | Model: {platform.node()}"
    elif sys_name == 'Linux':
        try:
            with open('/sys/class/dmi/id/sys_vendor') as f:
                manuf = f.read().strip()
            with open('/sys/class/dmi/id/product_name') as f:
                model = f.read().strip()
            if not manuf or manuf.isspace():
                manuf = "Unknown"
            if not model or model.isspace():
                model = "Unknown"
            return f"Brand: {manuf} | Model: {model}"
        except Exception:
            pass
        return f"Brand: Linux | Model: {platform.node()}"
    else:
        return f"Brand: {sys_name} | Model: {platform.node()}"

# ------------------- STATUS COLLECTION -------------------
def assemble_status(include_full: bool = True) -> dict:
    bm = get_brand_model()
    brand = None
    model = None
    m = re.search(r'Brand:\s*(.*?)\s*\|\s*Model:\s*(.*)', bm)
    if m:
        brand = m.group(1).strip() or "N/A"
        model = m.group(2).strip() or "N/A"
    
    status = {
        'timestamp': datetime.now().isoformat(),
        'brand': brand or 'N/A',
        'model': model or 'N/A'
    }
    
    return status

# ------------------- EXPORT -------------------
def export_status(status: dict, fmt: str, out_path: str, mode: str, pretty: bool) -> None:
    file_mode = 'a' if mode == 'append' else 'w'
    if fmt == 'json':
        with open(out_path, file_mode, encoding='utf-8') as f:
            if pretty:
                f.write(json.dumps(status, indent=2) + "\n")
            else:
                f.write(json.dumps(status) + "\n")
    elif fmt == 'text':
        with open(out_path, file_mode, encoding='utf-8') as f:
            f.write(f"Time: {status['timestamp']}\n")
            f.write(f"Brand: {status['brand']} | Model: {status['model']}\n")
            f.write('\n')

# ------------------- MAIN LOOP -------------------
def print_header() -> None:
    print("=" * 80)
    print("LAPTOP DEVICE HEALTH MONITOR".center(80))
    print(f"Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 80)

# ------------------- API / SERVER -------------------
LOG_FILE = 'laptop_monitor.log'
LATEST: dict = {}
HISTORY = {'timestamps': [], 'cpu': [], 'ram': [], 'battery': [], 'storage': []}
HISTORY_MAX = 120
_stop_event = threading.Event()

def format_seconds(seconds: int) -> str:
    if seconds is None or seconds < 0:
        return 'Calculating...'
    hrs = seconds // 3600
    mins = (seconds % 3600) // 60
    return f"{int(hrs)}h {int(mins)}m"

def get_system_info_structured() -> dict:
    bm = get_brand_model()
    m = re.search(r'Brand:\s*(.*?)\s*\|\s*Model:\s*(.*)', bm)
    manuf = m.group(1).strip() if m else platform.system()
    model = m.group(2).strip() if m else platform.node()
    
    # Get additional system info
    try:
        cpu_info = platform.processor()
        if not cpu_info or cpu_info.isspace():
            cpu_info = "Unknown"
    except:
        cpu_info = "Unknown"
    
    return {
        'manufacturer': manuf or 'N/A',
        'model': model or 'N/A',
        'os': f"{platform.system()} {platform.release()}",
        'os_version': platform.version(),
        'architecture': platform.architecture()[0],
        'cores': psutil.cpu_count(logical=False) or psutil.cpu_count(logical=True) or 1,
        'threads': psutil.cpu_count(logical=True) or 1,
        'processor': cpu_info
    }

def get_performance_structured() -> dict:
    cpu_percent = psutil.cpu_percent(interval=None)
    cpu_freq = None
    try:
        cf = psutil.cpu_freq()
        cpu_freq = int(cf.current) if cf and cf.current else None
    except Exception:
        cpu_freq = None
    
    v = psutil.virtual_memory()
    
    # Get disk usage for all partitions
    total_disk_space = 0
    used_disk_space = 0
    free_disk_space = 0
    main_disk_percent = 0
    
    try:
        # Get root partition (main drive)
        root = os.path.abspath(os.sep)
        try:
            d = psutil.disk_usage(root)
            total_disk_space = d.total / (1024 ** 3)
            used_disk_space = d.used / (1024 ** 3)
            free_disk_space = d.free / (1024 ** 3)
            main_disk_percent = d.percent
        except Exception:
            root = 'C:\\' if os.name == 'nt' else '/'
            d = psutil.disk_usage(root)
            total_disk_space = d.total / (1024 ** 3)
            used_disk_space = d.used / (1024 ** 3)
            free_disk_space = d.free / (1024 ** 3)
            main_disk_percent = d.percent
    except Exception:
        pass
    
    # Get network info
    net_io = psutil.net_io_counters()
    
    return {
        'cpu': {
            'percent': int(round(cpu_percent)), 
            'frequency': cpu_freq, 
            'process_count': len(psutil.pids()),
            'load_avg': [x / psutil.cpu_count() * 100 for x in psutil.getloadavg()] if hasattr(psutil, 'getloadavg') else []
        },
        'ram': {
            'total': round(v.total / (1024 ** 3), 1), 
            'used': round((v.total - v.available) / (1024 ** 3), 1), 
            'available': round(v.available / (1024 ** 3), 1), 
            'percent': int(round(v.percent))
        },
        'disk': {
            'total': round(total_disk_space, 1), 
            'used': round(used_disk_space, 1), 
            'free': round(free_disk_space, 1), 
            'percent': int(round(main_disk_percent)) if main_disk_percent > 0 else 0
        },
        'network': {
            'bytes_sent': net_io.bytes_sent,
            'bytes_recv': net_io.bytes_recv
        }
    }

def get_battery_structured() -> dict:
    batt = psutil.sensors_battery()
    if batt is None:
        return {
            'percent': None, 
            'plugged': None, 
            'status': 'N/A', 
            'secsleft': None, 
            'health': None, 
            'full_capacity': None,
            'design_capacity': None,
            'cycle_count': None,
            'time_calculated': {}
        }
    
    percent = int(round(batt.percent))
    plugged = bool(batt.power_plugged)
    secsleft = batt.secsleft if isinstance(batt.secsleft, (int, float)) and batt.secsleft >= 0 else None
    
    # Add reading to calculator
    battery_calculator.add_reading(percent, plugged, time.time())
    
    # Get calculated time
    calc_time = battery_calculator.calculate_time(percent, plugged)
    
    # Get battery health
    health, cycle_count, full_capacity = get_battery_health_value()
    
    # Get design capacity (approximate based on full capacity and health)
    design_capacity = None
    if health and full_capacity:
        design_capacity = int(full_capacity / (health / 100))
    
    status = 'Charging' if plugged else 'Discharging'
    
    # Calculate power drain (simplified estimation)
    power_drain = None
    if not plugged and percent < 100:
        # Simple estimation: assume average laptop battery is 50Wh
        # and discharge rate is proportional to percent drop
        if calc_time and calc_time['percent_per_hour']:
            power_drain = round(calc_time['percent_per_hour'] * 0.5, 1)  # 0.5W per %/hour
    
    # Format time remaining
    time_remaining = None
    if calc_time and calc_time['time_remaining']:
        time_remaining = calc_time['time_remaining']
    elif secsleft and secsleft > 0:
        hours = secsleft // 3600
        minutes = (secsleft % 3600) // 60
        time_remaining = f"{int(hours)}h {int(minutes)}m"
    
    return {
        'percent': percent, 
        'plugged': plugged, 
        'status': status, 
        'secsleft': secsleft, 
        'health': round(health, 1) if health else None, 
        'full_capacity': full_capacity,
        'design_capacity': design_capacity,
        'cycle_count': cycle_count,
        'time_calculated': calc_time,
        'time_remaining': time_remaining,
        'power_drain': power_drain
    }

def update_latest() -> None:
    try:
        sysinfo = get_system_info_structured()
        perf = get_performance_structured()
        batt = get_battery_structured()

        # Get disk information for all partitions
        disks = []
        for part in psutil.disk_partitions(all=False):
            try:
                u = psutil.disk_usage(part.mountpoint)
                # Skip CD-ROM drives and network drives
                if 'cdrom' in part.opts or part.fstype == '':
                    continue
                
                disks.append({
                    'device': part.device, 
                    'mountpoint': part.mountpoint, 
                    'fstype': part.fstype,
                    'total': round(u.total / (1024 ** 3), 1), 
                    'used': round(u.used / (1024 ** 3), 1), 
                    'free': round(u.free / (1024 ** 3), 1), 
                    'percent': int(round(u.percent))
                })
            except Exception:
                continue
        
        # If no disks found, add the main disk
        if not disks and perf['disk']['total'] > 0:
            disks.append({
                'device': 'C:' if os.name == 'nt' else '/',
                'mountpoint': 'C:\\' if os.name == 'nt' else '/',
                'fstype': 'NTFS' if os.name == 'nt' else 'ext4',
                'total': perf['disk']['total'],
                'used': perf['disk']['used'],
                'free': perf['disk']['free'],
                'percent': perf['disk']['percent']
            })

        # Get temperatures
        temperatures = []
        try:
            temps = psutil.sensors_temperatures()
            if temps:
                for name, entries in temps.items():
                    for entry in entries:
                        if entry.current is not None:
                            temperatures.append({
                                'label': entry.label or name,
                                'current': entry.current,
                                'high': entry.high,
                                'critical': entry.critical
                            })
        except AttributeError:
            pass

        # Get fan speeds if available
        fans = []
        try:
            fan_speeds = psutil.sensors_fans()
            if fan_speeds:
                for name, entries in fan_speeds.items():
                    for entry in entries:
                        fans.append({
                            'label': entry.label or name,
                            'current': entry.current
                        })
        except AttributeError:
            pass

        uptime_secs = int(time.time() - psutil.boot_time())
        uptime_str = format_seconds(uptime_secs)
        uptime = {
            'seconds': uptime_secs,
            'formatted': uptime_str,
            'boot_time': datetime.fromtimestamp(psutil.boot_time()).isoformat()
        }

        timestamp = datetime.now().strftime('%H:%M:%S')
        HISTORY['timestamps'].append(timestamp)
        HISTORY['cpu'].append(int(round(perf['cpu']['percent'])))
        HISTORY['ram'].append(int(round(perf['ram']['percent'])))
        HISTORY['battery'].append(int(round(batt['percent'])) if batt['percent'] is not None else 0)
        HISTORY['storage'].append(int(round(perf['disk']['percent'])) if perf['disk']['percent'] > 0 else 0)
        
        # Trim history
        for k in HISTORY:
            while len(HISTORY[k]) > HISTORY_MAX:
                HISTORY[k].pop(0)

        LATEST.clear()
        LATEST.update({
            'system': sysinfo,
            'battery': batt,
            'performance': perf,
            'disks': disks,
            'temperatures': temperatures,
            'fans': fans,
            'uptime': uptime,
            'timestamp': datetime.now().isoformat(),
            'history': HISTORY
        })

        # Append log
        try:
            with open(LOG_FILE, 'a', encoding='utf-8') as f:
                f.write(json.dumps({'timestamp': datetime.now().isoformat(), 'status': LATEST}, default=str) + '\n')
        except Exception:
            pass
    except Exception as e:
        # Non-fatal, keep running
        print(f"Error updating status: {e}")

class APIRequestHandler(SimpleHTTPRequestHandler):
    def end_headers(self):
        # Allow CORS for local development
        self.send_header('Access-Control-Allow-Origin', '*')
        super().end_headers()

    def do_GET(self):
        if self.path == '/data':
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-cache')
            self.end_headers()
            resp = json.dumps(LATEST, default=str).encode('utf-8')
            self.wfile.write(resp)
            return
        elif self.path == '/logs':
            try:
                with open(LOG_FILE, 'r', encoding='utf-8') as f:
                    data = f.read()
                self.send_response(200)
                self.send_header('Content-Type', 'text/plain; charset=utf-8')
                self.end_headers()
                self.wfile.write(data.encode('utf-8'))
            except FileNotFoundError:
                self.send_response(404)
                self.end_headers()
            return
        elif self.path == '/':
            self.path = '/index.html'
            return super().do_GET()
        else:
            # Serve static files
            return super().do_GET()

def run_server(port: int = 8000) -> None:
    server = ThreadingHTTPServer(('127.0.0.1', port), APIRequestHandler)
    print(f"Serving HTTP on http://127.0.0.1:{port}/ (control-C to stop)")
    print("Press Ctrl+C to stop the server")

    # Start updater thread
    updater = threading.Thread(target=_updater_loop, daemon=True)
    updater.start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\nShutting down server...')
        _stop_event.set()
        server.shutdown()
        server.server_close()

def _updater_loop() -> None:
    while not _stop_event.is_set():
        update_latest()
        _stop_event.wait(REFRESH_INTERVAL)

def main() -> None:
    parser = argparse.ArgumentParser(description='Laptop Device Health Monitor')
    parser.add_argument('--export', choices=['json', 'text', 'none'], default='json')
    parser.add_argument('--out', default='device_health.json')
    parser.add_argument('--mode', choices=['append', 'overwrite', 'snapshot'], default='append')
    parser.add_argument('--pretty', action='store_true')
    parser.add_argument('--no-console', action='store_true')
    parser.add_argument('--no-full', action='store_true')
    parser.add_argument('--serve', action='store_true', help='Serve web UI and API on specified port')
    parser.add_argument('--port', type=int, default=8000, help='Port for the web server (default: 8000)')
    args = parser.parse_args()

    if args.serve:
        # Initialize first data point
        update_latest()
        run_server(args.port)
        return

    print("Starting Laptop Device Health Monitor. Press Ctrl+C to exit.")
    is_snapshot = args.mode == 'snapshot'
    
    try:
        while True:
            clear_console()
            status = assemble_status(include_full=not args.no_full)
            
            if not args.no_console:
                print_header()
                print(f"Brand: {status['brand']} | Model: {status['model']}")
                
                # Get current data
                perf = get_performance_structured()
                batt = get_battery_structured()
                
                # Display battery info
                if batt['percent'] is not None:
                    print(f"Battery: {batt['percent']}% ({batt['status']})")
                    if batt['health']:
                        print(f"Battery Health: {batt['health']:.1f}%")
                else:
                    print("Battery: N/A")
                
                # Display CPU info
                print(f"CPU: {perf['cpu']['percent']}% | Cores: {perf['cpu']['process_count']}")
                if perf['cpu']['frequency']:
                    print(f"CPU Frequency: {perf['cpu']['frequency']} MHz")
                
                # Display RAM info
                print(f"RAM: {perf['ram']['percent']}% used ({perf['ram']['used']:.1f}GB / {perf['ram']['total']:.1f}GB)")
                
                # Display disk info
                if perf['disk']['total'] > 0:
                    print(f"Storage: {perf['disk']['percent']}% used ({perf['disk']['used']:.1f}GB / {perf['disk']['total']:.1f}GB)")
                
                print("\n" + "=" * 80)
                print(f"Refresh every {REFRESH_INTERVAL} seconds. Press Ctrl+C to stop.")
                print("=" * 80)
            
            if args.export != 'none':
                export_status(status, args.export, args.out, args.mode, args.pretty)
            
            if is_snapshot:
                break
            
            time.sleep(max(0, REFRESH_INTERVAL - 1))
    
    except KeyboardInterrupt:
        print("\nExiting. Goodbye!")

if __name__ == '__main__':
    main()