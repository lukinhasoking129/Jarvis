"""System metrics collector for Central panel.

Collects CPU, RAM, GPU, temperatures, and weather data in a background daemon thread.
Thread-safe snapshot publishing with lock. Never blocks the main tick().
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Optional

# Optional dependencies
try:
    import psutil
    PSUTIL_AVAILABLE = True
except ImportError:
    PSUTIL_AVAILABLE = False
    psutil = None  # type: ignore

try:
    import pynvml
    PYNVML_AVAILABLE = True
except ImportError:
    PYNVML_AVAILABLE = False
    pynvml = None  # type: ignore

try:
    import wmi
    WMI_AVAILABLE = True
except (ImportError, PermissionError, OSError):
    WMI_AVAILABLE = False
    wmi = None  # type: ignore


# Chassis type constants (Win32_SystemEnclosure.ChassisTypes)
PORTABLE_CHASSIS = {8, 9, 10, 11, 14, 30, 31, 32}
DESKTOP_CHASSIS = {3, 4, 5, 6, 7, 13, 15, 16, 35, 36}


def _sanitize_float(value: Optional[float], decimals: int = 1) -> Optional[float]:
    """Sanitize float: return None for NaN/inf, round to decimals."""
    if value is None:
        return None
    try:
        f = float(value)
        if not math.isfinite(f):
            return None
        return round(f, decimals)
    except (ValueError, TypeError):
        return None


def _load_config():
    """Load configuration from environment or config file."""
    # Environment variables take precedence
    lat = os.environ.get('JARVIS_LAT')
    lon = os.environ.get('JARVIS_LON')
    place = os.environ.get('JARVIS_LOCAL_NAME')
    
    if lat and lon:
        return float(lat), float(lon), place or 'Local configurado'
    
    # Try config file
    config_path = Path.home() / '.jarvis' / 'config.json'
    if config_path.exists():
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
            lat = cfg.get('latitude')
            lon = cfg.get('longitude')
            place = cfg.get('local_name')
            if lat is not None and lon is not None:
                return float(lat), float(lon), place or 'Local configurado'
        except Exception:
            pass
    
    # Default to São Paulo
    return -23.55, -46.63, 'São Paulo, BR'


def _config_path(path=None):
    return Path(path) if path is not None else Path.home() / '.jarvis' / 'config.json'


def load_location(path=None):
    """Cidade do config.json (local_name, latitude, longitude), ou None se faltar ou estiver inválida."""
    try:
        with open(_config_path(path), 'r', encoding='utf-8') as f:
            cfg = json.load(f)
        if cfg.get('latitude') is None or cfg.get('longitude') is None:
            return None
        return {'local_name': cfg.get('local_name') or 'Local configurado',
                'latitude': float(cfg['latitude']), 'longitude': float(cfg['longitude'])}
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def save_location(local_name, latitude, longitude, path=None):
    """Grava a cidade no config.json mantendo as outras chaves. Arquivo inválido não é sobrescrito."""
    target = _config_path(path)
    try:
        cfg = json.loads(target.read_text(encoding='utf-8')) if target.exists() else {}
    except (OSError, ValueError):
        cfg = None
    if not isinstance(cfg, dict):
        raise ValueError('O arquivo ~/.jarvis/config.json está com erro e não foi alterado.')
    cfg.update({'local_name': local_name, 'latitude': latitude, 'longitude': longitude})
    tmp = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix='.config.', suffix='.tmp', dir=target.parent)
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
        tmp = None
    except OSError as exc:
        raise ValueError('Não consegui gravar a cidade. Confira a pasta ~/.jarvis.') from exc
    finally:
        if tmp is not None:
            Path(tmp).unlink(missing_ok=True)


class _SourceBackoff:
    """Retry schedule for sensor sources that are unavailable on this machine.

    Each failure doubles the wait (30 s, 60 s, 120 s...) up to 600 s; a success
    resets the source. The clock is injected so tests never sleep.
    """
    BASE_S = 30.0
    MAX_S = 600.0

    def __init__(self, clock):
        self._clock = clock
        self._failures: dict = {}
        self._retry_at: dict = {}

    def ready(self, source: str) -> bool:
        retry_at = self._retry_at.get(source)
        return retry_at is None or self._clock() >= retry_at

    def failed(self, source: str) -> None:
        count = self._failures.get(source, 0) + 1
        self._failures[source] = count
        delay = min(self.BASE_S * (2 ** (count - 1)), self.MAX_S)
        self._retry_at[source] = self._clock() + delay

    def succeeded(self, source: str) -> None:
        self._failures.pop(source, None)
        self._retry_at.pop(source, None)


class SystemMetrics:
    """Background collector for system metrics.
    
    Runs a daemon thread that samples every 2s (weather every 10min).
    Thread-safe snapshot() returns a copy of the latest data.
    """
    
    def __init__(self):
        self._lock = threading.Lock()
        self._data = {
            'cpu': {'percent': None},
            'ram': {'percent': None, 'used_gb': None, 'total_gb': None},
            'gpu': {'name': None, 'percent': None, 'vram_used_gb': None, 'vram_total_gb': None},
            'temps': {'cpu_c': None, 'gpu_c': None, 'source': None},
            'weather': {'place': None, 'temp_c': None, 'feels_c': None, 'text': None, 'age_s': None, 'stale': True},
            'age_s': None,
            'device': {'kind': 'unknown'},
            'battery': None,
        }
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._weather_thread: Optional[threading.Thread] = None
        self._last_weather_fetch = 0.0
        self._weather_cache: Optional[dict] = None
        self._weather_age = 0.0
        self._weather_stale = True
        self._weather_place = 'São Paulo, BR'
        self._lat = -23.55
        self._lon = -46.63
        self._psutil_warned = False
        self._pynvml_warned = False
        self._wmi_warned = False
        self._libre_warned = False
        self._device_detected = False
        self._battery_warned = False
        self._clock = time.monotonic
        self._sources = _SourceBackoff(lambda: self._clock())
        self._nvml_inited = False

    def start(self):
        """Start the background collection threads."""
        if self._running:
            return
        self._running = True
        
        # Detect device type once at startup
        self._detect_device_type()
        
        # Main metrics thread (2s interval)
        self._thread = threading.Thread(target=self._run, daemon=True, name='SystemMetrics')
        self._thread.start()
        
        # Weather thread (10min interval)
        self._weather_thread = threading.Thread(target=self._run_weather, daemon=True, name='SystemMetricsWeather')
        self._weather_thread.start()
        
        # Load config
        self._lat, self._lon, self._weather_place = _load_config()
        self._data['weather']['place'] = self._weather_place
    
    def stop(self):
        """Stop the background threads."""
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        if self._weather_thread and self._weather_thread.is_alive():
            self._weather_thread.join(timeout=1.0)
        if self._nvml_inited:
            try:
                pynvml.nvmlShutdown()
            except Exception:
                pass
            self._nvml_inited = False

    def snapshot(self) -> dict:
        """Return a thread-safe copy of the latest metrics."""
        with self._lock:
            # Add current age
            data = {k: v.copy() if isinstance(v, dict) else v for k, v in self._data.items()}
            data['age_s'] = round(time.time() - self._last_update if hasattr(self, '_last_update') else 0, 1)
            return data
    
    def _run(self):
        """Main collection loop (2s interval)."""
        while self._running:
            start = time.time()
            try:
                self._collect_cpu_ram()
                self._collect_gpu()
                self._collect_temps()
                self._collect_battery()
            except Exception as e:
                # Log but don't crash
                print(f'[SystemMetrics] Error collecting metrics: {e}')
            
            with self._lock:
                self._last_update = time.time()
                # Update weather age
                if self._weather_cache:
                    self._data['weather']['age_s'] = round(time.time() - self._last_weather_fetch, 1)
                    self._data['weather']['stale'] = self._weather_stale
            
            # Sleep to maintain 2s interval
            elapsed = time.time() - start
            sleep_time = max(0.1, 2.0 - elapsed)
            time.sleep(sleep_time)
    
    def _run_weather(self):
        """Weather collection loop (10min interval)."""
        while self._running:
            try:
                self._fetch_weather()
            except Exception as e:
                print(f'[SystemMetrics] Error fetching weather: {e}')
            
            # Sleep 10 minutes (600s), but check _running every 30s
            for _ in range(20):
                if not self._running:
                    break
                time.sleep(30)

    def _detect_device_type(self):
        """Detect device type (notebook/desktop/unknown) once at startup.
        
        Uses Win32_SystemEnclosure.ChassisTypes via PowerShell/WMI.
        Portable: 8,9,10,11,14,30,31,32
        Desktop: 3,4,5,6,7,13,15,16,35,36
        Fallback: psutil.sensors_battery() presence
        """
        kind = 'unknown'
        
        # Try PowerShell Get-CimInstance first (more reliable on Windows)
        try:
            ps_cmd = [
                'powershell', '-NoProfile', '-Command',
                'Get-CimInstance Win32_SystemEnclosure | Select-Object -ExpandProperty ChassisTypes'
            ]
            # Use CREATE_NO_WINDOW to avoid console flash
            creationflags = 0
            if hasattr(subprocess, 'CREATE_NO_WINDOW'):
                creationflags = subprocess.CREATE_NO_WINDOW
            
            result = subprocess.run(
                ps_cmd,
                capture_output=True,
                text=True,
                timeout=3,
                creationflags=creationflags
            )
            
            if result.returncode == 0 and result.stdout.strip():
                # ChassisTypes can be an array, take the first
                for line in result.stdout.strip().split('\n'):
                    line = line.strip()
                    if line.isdigit():
                        chassis = int(line)
                        if chassis in PORTABLE_CHASSIS:
                            kind = 'notebook'
                        elif chassis in DESKTOP_CHASSIS:
                            kind = 'desktop'
                        break
        except (subprocess.TimeoutExpired, FileNotFoundError, ValueError, IndexError):
            pass
        
        # Fallback to WMI if PowerShell failed
        if kind == 'unknown' and WMI_AVAILABLE:
            try:
                c = wmi.WMI()
                for enclosure in c.Win32_SystemEnclosure():
                    chassis_types = enclosure.ChassisTypes
                    if chassis_types:
                        for chassis in chassis_types:
                            if chassis in PORTABLE_CHASSIS:
                                kind = 'notebook'
                                break
                            elif chassis in DESKTOP_CHASSIS:
                                kind = 'desktop'
                                break
                        if kind != 'unknown':
                            break
            except Exception:
                pass
        
        # Final fallback: check for battery presence
        if kind == 'unknown' and PSUTIL_AVAILABLE:
            try:
                battery = psutil.sensors_battery()
                if battery is not None:
                    kind = 'notebook'
            except Exception:
                pass
        
        with self._lock:
            self._data['device']['kind'] = kind
        
        self._device_detected = True
        print(f'[SystemMetrics] Device type detected: {kind}')

    def _collect_battery(self):
        """Collect battery info (only for notebook)."""
        # Only collect battery if device is notebook
        with self._lock:
            is_notebook = self._data['device'].get('kind') == 'notebook'
        
        if not is_notebook:
            with self._lock:
                self._data['battery'] = None
            return
        
        if not PSUTIL_AVAILABLE:
            with self._lock:
                self._data['battery'] = None
            return
        
        try:
            battery = psutil.sensors_battery()
            if battery is None:
                with self._lock:
                    self._data['battery'] = {'percent': None, 'plugged': None, 'secs_left': None}
                return
            
            percent = _sanitize_float(battery.percent)
            plugged = battery.power_plugged
            secs_left = battery.secsleft
            
            # Handle special psutil values
            if secs_left in (psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN):
                secs_left = None
            
            with self._lock:
                self._data['battery'] = {
                    'percent': percent,
                    'plugged': plugged,
                    'secs_left': _sanitize_float(secs_left) if secs_left is not None else None
                }
        except Exception as e:
            if not self._battery_warned:
                print(f'[SystemMetrics] Battery collection error: {e}')
                self._battery_warned = True
            with self._lock:
                self._data['battery'] = {'percent': None, 'plugged': None, 'secs_left': None}
    
    def _fetch_weather(self):
        """Fetch weather from Open-Meteo (no API key needed)."""
        url = (
            f'https://api.open-meteo.com/v1/forecast?'
            f'latitude={self._lat}&longitude={self._lon}'
            f'&current=temperature_2m,apparent_temperature,weather_code'
            f'&timezone=auto'
        )
        
        req = urllib.request.Request(url, headers={'User-Agent': 'Jarvis/1.0'})
        try:
            with urllib.request.urlopen(req, timeout=5) as response:
                data = json.loads(response.read().decode('utf-8'))
            
            current = data.get('current', {})
            temp = _sanitize_float(current.get('temperature_2m'))
            feels = _sanitize_float(current.get('apparent_temperature'))
            code = current.get('weather_code')
            
            # Map weather code to Portuguese text
            weather_text = self._weather_code_to_text(code)
            
            with self._lock:
                self._weather_cache = {
                    'temp_c': temp,
                    'feels_c': feels,
                    'text': weather_text,
                }
                self._last_weather_fetch = time.time()
                self._weather_stale = False
                self._data['weather']['temp_c'] = temp
                self._data['weather']['feels_c'] = feels
                self._data['weather']['text'] = weather_text
                self._data['weather']['age_s'] = 0
                self._data['weather']['stale'] = False
        except Exception as e:
            print(f'[SystemMetrics] Weather fetch failed: {e}')
            with self._lock:
                self._weather_stale = True
                if self._weather_cache:
                    self._data['weather']['age_s'] = round(time.time() - self._last_weather_fetch, 1)
                    self._data['weather']['stale'] = True
    
    @staticmethod
    def _weather_code_to_text(code: Optional[int]) -> Optional[str]:
        """Map WMO weather codes to Portuguese descriptions."""
        if code is None:
            return None
        mapping = {
            0: 'Céu limpo',
            1: 'Principalmente limpo',
            2: 'Parcialmente nublado',
            3: 'Nublado',
            45: 'Nevoeiro',
            48: 'Nevoeiro depositante',
            51: 'Chuvisco leve',
            53: 'Chuvisco moderado',
            55: 'Chuvisco intenso',
            56: 'Chuvisco gelado leve',
            57: 'Chuvisco gelado intenso',
            61: 'Chuva leve',
            63: 'Chuva moderada',
            65: 'Chuva forte',
            66: 'Chuva gelada leve',
            67: 'Chuva gelada forte',
            71: 'Neve leve',
            73: 'Neve moderada',
            75: 'Neve forte',
            77: 'Grãos de neve',
            80: 'Pancadas de chuva leves',
            81: 'Pancadas de chuva moderadas',
            82: 'Pancadas de chuva violentas',
            85: 'Pancadas de neve leves',
            86: 'Pancadas de neve fortes',
            95: 'Tempestade',
            96: 'Tempestade com granizo leve',
            99: 'Tempestade com granizo forte',
        }
        return mapping.get(code, f'Código {code}')
    
    def _collect_cpu_ram(self):
        """Collect CPU and RAM usage via psutil."""
        if not PSUTIL_AVAILABLE:
            if not self._psutil_warned:
                print('[SystemMetrics] psutil not available - CPU/RAM metrics disabled')
                self._psutil_warned = True
            with self._lock:
                self._data['cpu']['percent'] = None
                self._data['ram']['percent'] = None
                self._data['ram']['used_gb'] = None
                self._data['ram']['total_gb'] = None
            return
        
        try:
            # CPU percent (non-blocking)
            cpu_pct = psutil.cpu_percent(interval=None)
            
            # RAM
            mem = psutil.virtual_memory()
            ram_pct = mem.percent
            used_gb = mem.used / (1024**3)
            total_gb = mem.total / (1024**3)
            
            with self._lock:
                self._data['cpu']['percent'] = _sanitize_float(cpu_pct)
                self._data['ram']['percent'] = _sanitize_float(ram_pct)
                self._data['ram']['used_gb'] = _sanitize_float(used_gb)
                self._data['ram']['total_gb'] = _sanitize_float(total_gb)
        except Exception as e:
            print(f'[SystemMetrics] CPU/RAM collection error: {e}')
    
    def _collect_gpu(self):
        """Collect GPU usage via pynvml or nvidia-smi."""
        # Try pynvml first (initialized once; shut down in stop())
        if PYNVML_AVAILABLE and self._sources.ready('nvml'):
            try:
                if not self._nvml_inited:
                    pynvml.nvmlInit()
                    self._nvml_inited = True
                handle = pynvml.nvmlDeviceGetHandleByIndex(0)
                name = pynvml.nvmlDeviceGetName(handle)
                if isinstance(name, bytes):
                    name = name.decode('utf-8')
                
                util = pynvml.nvmlDeviceGetUtilizationRates(handle)
                mem_info = pynvml.nvmlDeviceGetMemoryInfo(handle)
                temp = pynvml.nvmlDeviceGetTemperature(handle, pynvml.NVML_TEMPERATURE_GPU)
                
                with self._lock:
                    self._data['gpu']['name'] = name
                    self._data['gpu']['percent'] = _sanitize_float(util.gpu)
                    self._data['gpu']['vram_used_gb'] = _sanitize_float(mem_info.used / (1024**3))
                    self._data['gpu']['vram_total_gb'] = _sanitize_float(mem_info.total / (1024**3))
                    self._data['temps']['gpu_c'] = _sanitize_float(temp)
                    if self._data['temps']['source'] is None:
                        self._data['temps']['source'] = 'pynvml'
                self._sources.succeeded('nvml')
                return
            except Exception:
                self._sources.failed('nvml')  # Fall through to nvidia-smi

        # Try nvidia-smi
        if self._sources.ready('nvidia-smi'):
            try:
                # Use CREATE_NO_WINDOW to avoid console flash on Windows
                creationflags = 0
                if hasattr(subprocess, 'CREATE_NO_WINDOW'):
                    creationflags = subprocess.CREATE_NO_WINDOW

                result = subprocess.run(
                    ['nvidia-smi',
                     '--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu',
                     '--format=csv,noheader,nounits'],
                    capture_output=True,
                    text=True,
                    timeout=2,
                    creationflags=creationflags
                )

                if result.returncode == 0 and result.stdout.strip():
                    line = result.stdout.strip().split('\n')[0]
                    parts = [p.strip() for p in line.split(',')]
                    if len(parts) >= 5:
                        name = parts[0]
                        gpu_pct = float(parts[1])
                        vram_used = float(parts[2]) / 1024  # MiB to GiB
                        vram_total = float(parts[3]) / 1024
                        gpu_temp = float(parts[4])

                        with self._lock:
                            self._data['gpu']['name'] = name
                            self._data['gpu']['percent'] = _sanitize_float(gpu_pct)
                            self._data['gpu']['vram_used_gb'] = _sanitize_float(vram_used)
                            self._data['gpu']['vram_total_gb'] = _sanitize_float(vram_total)
                            self._data['temps']['gpu_c'] = _sanitize_float(gpu_temp)
                            if self._data['temps']['source'] is None:
                                self._data['temps']['source'] = 'nvidia-smi'
                        self._sources.succeeded('nvidia-smi')
                        return
            except (FileNotFoundError, subprocess.TimeoutExpired, ValueError, IndexError):
                pass
            # No GPU from nvidia-smi (missing, no device, or unparsable): back off
            self._sources.failed('nvidia-smi')

        # GPU not available
        with self._lock:
            self._data['gpu']['name'] = None
            self._data['gpu']['percent'] = None
            self._data['gpu']['vram_used_gb'] = None
            self._data['gpu']['vram_total_gb'] = None
            if self._data['temps']['gpu_c'] is None:
                self._data['temps']['gpu_c'] = None
    
    def _collect_temps(self):
        """Collect system temperatures.
        
        Priority:
        1. LibreHardwareMonitor/OpenHardwareMonitor via WMI (if running)
        2. psutil.sensors_temperatures() (Linux/macOS, some Windows)
        3. GPU temperature as fallback (labeled "GPU")
        """
        cpu_temp = None
        source = self._data['temps'].get('source')
        
        # Try LibreHardwareMonitor/OpenHardwareMonitor via WMI (backs off while the namespace is missing)
        if WMI_AVAILABLE and self._sources.ready('lhm'):
            reached = False
            # Try LibreHardwareMonitor namespace first
            for namespace in [r'root\LibreHardwareMonitor', r'root\OpenHardwareMonitor']:
                try:
                    c = wmi.WMI(namespace=namespace)
                except Exception:
                    continue
                reached = True
                try:
                    sensors = c.Sensor()
                    for sensor in sensors:
                        # "Distance to TjMax" é a folga até o limite, não a temperatura.
                        if sensor.SensorType == 'Temperature' and 'distance' not in sensor.Name.lower():
                            name = sensor.Name.lower()
                            val = float(sensor.Value)
                            if 'cpu' in name or 'package' in name or 'core' in name:
                                if cpu_temp is None or val > cpu_temp:
                                    cpu_temp = val
                                    source = 'LibreHardwareMonitor' if 'Libre' in namespace else 'OpenHardwareMonitor'
                    if cpu_temp is not None:
                        break
                except Exception:
                    continue
            if reached:
                self._sources.succeeded('lhm')
            else:
                self._sources.failed('lhm')
                if not self._libre_warned:
                    print('[SystemMetrics] LibreHardwareMonitor/OpenHardwareMonitor WMI not available')
                    self._libre_warned = True
        
        # Try psutil.sensors_temperatures()
        if cpu_temp is None and PSUTIL_AVAILABLE and hasattr(psutil, 'sensors_temperatures'):
            try:
                temps = psutil.sensors_temperatures()
                if temps:
                    # Look for CPU package/core temps
                    for name, entries in temps.items():
                        name_lower = name.lower()
                        if any(kw in name_lower for kw in ['cpu', 'core', 'package', 'k10temp', 'coretemp', 'acpitz']):
                            for entry in entries:
                                if entry.current is not None:
                                    if cpu_temp is None or entry.current > cpu_temp:
                                        cpu_temp = entry.current
                                        source = f'psutil:{name}'
            except Exception:
                pass
        
        # Fallback: use GPU temperature if available, labeled as GPU
        gpu_temp = self._data['temps'].get('gpu_c')
        
        with self._lock:
            self._data['temps']['cpu_c'] = _sanitize_float(cpu_temp)
            # Keep gpu_c as is (already set by _collect_gpu)
            if cpu_temp is not None:
                self._data['temps']['source'] = source
            elif gpu_temp is not None and self._data['temps']['source'] is None:
                self._data['temps']['source'] = 'GPU (fallback)'


# Global instance for easy access
_system_metrics: Optional[SystemMetrics] = None


def initialize(app) -> SystemMetrics:
    """Initialize and start system metrics collector."""
    global _system_metrics
    if _system_metrics is None:
        _system_metrics = SystemMetrics()
        _system_metrics.start()
    return _system_metrics


def close(app):
    """Stop system metrics collector."""
    global _system_metrics
    if _system_metrics is not None:
        _system_metrics.stop()
        _system_metrics = None


def get_snapshot() -> dict:
    """Get current system metrics snapshot."""
    if _system_metrics is not None:
        return _system_metrics.snapshot()
    return {
        'cpu': {'percent': None},
        'ram': {'percent': None, 'used_gb': None, 'total_gb': None},
        'gpu': {'name': None, 'percent': None, 'vram_used_gb': None, 'vram_total_gb': None},
        'temps': {'cpu_c': None, 'gpu_c': None, 'source': None},
        'weather': {'place': 'São Paulo, BR', 'temp_c': None, 'feels_c': None, 'text': None, 'age_s': None, 'stale': True},
        'age_s': None,
        'device': {'kind': 'unknown'},
        'battery': None,
    }