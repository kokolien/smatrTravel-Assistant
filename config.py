import os
from pathlib import Path

from dotenv import load_dotenv


project_root = Path(__file__).resolve().parent
load_dotenv(project_root / ".env")
env = os.getenv("SMARTVOYAGE_ENV", "dev")


class Config:
    def __init__(self):
        self.base_url = os.getenv(
            "DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"
        )
        self.api_key = os.getenv("DASHSCOPE_API_KEY")
        self.model_name = os.getenv("DASHSCOPE_MODEL", "qwen3.7-plus")

        self.port = int(os.getenv("MYSQL_PORT", "3307"))
        self.get_mysql_config(env)
        self.log_file = os.path.join(project_root, "logs", "app.log")

        self.city_codes = {
            "北京": "101010100",
            "上海": "101020100",
            "杭州": "101280101",
            "南京": "101190101",
            "成都": "101270101",
            "广州": "101280101",
        }
        self.weather_api_key = os.getenv("QWEATHER_API_KEY", "")
        self.weather_api_host = os.getenv("QWEATHER_API_HOST", "")
        self.weather_base_url = (
            f"https://{self.weather_api_host.rstrip('/')}" if self.weather_api_host else ""
        )
        self.weather_timezone = "Asia/Shanghai"
        self.weather_schedule_time = "01:00"
        self.weather_source = os.getenv("WEATHER_SOURCE", "api")

        self.milvus_host = os.getenv("MILVUS_HOST", "localhost")
        self.milvus_port = int(os.getenv("MILVUS_PORT", "19530"))
        self.tour_group_collection = os.getenv("MILVUS_COLLECTION", "tour_groups")
        self.embedding_url = os.getenv(
            "DASHSCOPE_EMBEDDING_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings"
        )
        self.embedding_dim = 1024

        self.intent = {
            "weather": "WeatherQueryAssistant",
            "flight": "TicketAssistant",
            "train": "TicketAssistant",
            "concert": "TicketAssistant",
            "order": "TicketAssistant",
            "car_rental": "TripAssistant",
            "tour_group": "TripAssistant",
            "insurance": "TripAssistant",
            "trip_order": "TripAssistant",
        }
        self.temperature = 0.1

    def get_mysql_config(self, env: str):
        """优先使用当前环境的 MySQL 配置，再回退到通用配置。"""
        prefix = f"MYSQL_{env.upper()}_"
        self.host = os.getenv(prefix + "HOST", os.getenv("MYSQL_HOST", "localhost"))
        self.user = os.getenv(prefix + "USER", os.getenv("MYSQL_USER", "smart_voyage"))
        self.password = os.getenv(prefix + "PASSWORD", os.getenv("MYSQL_PASSWORD", ""))
        self.database = os.getenv(prefix + "DATABASE", os.getenv("MYSQL_DATABASE", "travel_rag"))
        return self.host, self.user, self.password, self.database
