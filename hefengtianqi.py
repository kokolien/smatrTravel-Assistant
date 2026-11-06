import json
import requests
from sqlalchemy.testing.config import ident

api_host ='n66yw464ru.re.qweatherapi.com'
api_key = 'f7c3d3f1ce594dcd87144d379c592800'

def get_city_location(cityname):
    url = f'https://{api_host}/geo/v2/city/lookup?location={cityname}'
    headers = {
        'X-QW-API-Key': api_key
    }
    response = requests.get(url, headers=headers)
    return response.json()['location'][0]['id'] # json.dumps(response.json())

def get_weather(location_id):
    url = f'https://{api_host}/v7/weather/3d?location={location_id}'
    headers = {
        'X-QW-API-Key': api_key
    }
    response = requests.get(url, headers=headers)
    return json.dumps(response.json(),indent=4,ensure_ascii=False) # json.dumps(response.json()

if __name__ == '__main__':
    # res = get_city_location('广州')
    res = get_weather(get_city_location('成都'))

    print(res)