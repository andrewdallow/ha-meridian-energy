![Company logo](https://github.com/home-assistant/brands/blob/87e2d7c60931ee822776d2204244ef3eff4d22cf/custom_integrations/meridian_energy/logo.png?raw=true)

# Meridian Energy integration for Home Assistant
![image](https://github.com/andrewdallow/ha-meridian-energy/assets/50791984/26e62938-ea81-4e7f-86a2-c5adf7da5d1f)

Note: This project targets Python 3.14+. Use the provided `scripts/setup` which will prefer `python3.14` when available.
## How it works

Meridian moved MyMeridian to a new website (app.meridianenergy.nz) in July 2026. Version 3 of this integration uses the same API as that site:

* You sign in with your email. Meridian emails you a code, and you enter it in Home Assistant. No password is stored.
* The integration keeps the long-lived sign-in token, so you only enter a code again if Meridian ends the session. Home Assistant then shows a **Re-authenticate** prompt.
* Every 3 hours it imports your hourly usage into two long-term statistics for the Energy dashboard:
  * `meridian_energy:consumption` (kWh)
  * `meridian_energy:cost` (NZD including GST, from Meridian's per-hour cost; the daily fixed charge is not included)
* Only actual meter reads are imported. Meridian's data usually arrives a day late.

## Getting started
You will need an existing active consumer Meridian Energy account that can sign in at https://app.meridianenergy.nz.

## Installation

### HACS (recommended)
1. [Install HACS](https://hacs.xyz/docs/setup/download), if you did not already
2. [![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=andrewdallow&repository=ha-meridian-energy&category=integration)
3. Install the Meridian Energy integration
4. Restart Home Assistant

### Manually
Copy all files in the custom_components/meridian_energy folder to your Home Assistant folder *config/custom_components/meridian_energy*.

### Setup
Add **Meridian Energy** from **Settings > Devices & services**, enter your email, then enter the code Meridian emails you. If your login has more than one property, pick the one to import.

Then open **Settings > Dashboards > Energy**, add a grid consumption source using **Meridian Energy consumption**, and choose **Use an entity tracking the total costs** with **Meridian Energy cost**.

## Upgrading from version 2

Version 2 signed in with a password on the old site, which no longer works.

1. After updating, Home Assistant shows a **Re-authenticate** prompt for Meridian Energy. Confirm your email and enter the emailed code.
2. On its first run, the integration imports everything from where the old day/night statistics (`meridian_energy:consumption_day` and `meridian_energy:consumption_night`) stopped, so no hours are counted twice.
3. In the Energy dashboard, keep the old day/night sources for their history and add the new consumption and cost statistics as described above.

## Future enhancements
Your support is welcomed.

* Support for importing more than one property per config entry
* Solar export (`GENERATION` readings) as a "return to grid" statistic

## Acknowledgements
This integration is not supported / endorsed by, nor affiliated with, Meridian Energy.
