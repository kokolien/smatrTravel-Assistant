import json
import requests

from config import Config

config = Config()

def get_city_location(cityname):
    url = f'{config.weather_base_url}/geo/v2/city/lookup?location={cityname}'
    headers = {
        'X-QW-API-Key': config.weather_api_key
    }
    response = requests.get(url, headers=headers)
    return response.json()['location'][0]['id']

def get_weather(location_id):
    url = f'{config.weather_base_url}/v7/weather/3d?location={location_id}'
    headers = {
        'X-QW-API-Key': config.weather_api_key
    }
    response = requests.get(url, headers=headers)
    return json.dumps(response.json(),indent=4,ensure_ascii=False) # json.dumps(response.json()

if __name__ == '__main__':
    # res = get_city_location('广州')
    res = get_weather(get_city_location('成都'))

    print(res)