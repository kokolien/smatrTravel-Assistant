import requests
import json

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from smart_voyage.config import Config

config = Config()

def get_city_id(city_name):
    url = f'{config.weather_base_url}/geo/v2/city/lookup?location={city_name}'
    headers = {
        'X-QW-Api-Key': config.weather_api_key
    }
    response = requests.get(url, headers=headers)
    if response.status_code == 200:
        print(json.dumps(response.json(), indent=4, ensure_ascii=False))
        print(response.json()['location'][0]['id'])
        return response.json()['location'][0]['id']
    else :
        print('解析失败')
        return ''


def get_weather(location_id):
    url= f'{config.weather_base_url}/v7/weather/3d?location={location_id}'
    headers = {
        'X-QW-Api-Key': config.weather_api_key
    }
    response = requests.get(url, headers=headers)
    if response.status_code == 200:
        print(json.dumps(response.json(),indent=4,ensure_ascii=False))

if __name__=='__main__':
    location_id = get_city_id('广州')
    weather = get_weather(location_id)
