# This file is where you keep secret settings, passwords, and tokens!
# If you put them in the code you risk committing that info or sharing it
# which would be not great. So, instead, keep it all in this one file and
# keep it a secret.

secrets = {
    'ssid' : 'my_wifi_ssid',
    'password' : 'my_wifi_password',
    'timezone' : "America/Chicago", # http://worldtimeapi.org/timezones
    # device-api (https://api.yeazel.net): clock data, and where errors are logged.
    # The key comes from registering this board with an invite code.
    'device_api_url': 'https://api.yeazel.net',
    'device_api_key': '<device_id>.<secret>',
    'clock_profile': '<profile id>',
}
