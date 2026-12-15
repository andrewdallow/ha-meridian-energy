<img src="https://raw.githubusercontent.com/andrewdallow/ha-meridian-energy/main/custom_components/meridian_energy/brand/icon.png" alt="Meridian Energy" width="128">

# Meridian Energy integration for Home Assistant

Imports your hourly electricity usage, costs and billing details from [MyMeridian](https://app.meridianenergy.nz) into Home Assistant, for the Energy dashboard and your automations.

## How it works

Meridian moved MyMeridian to a new website (app.meridianenergy.nz) in July 2026. Version 3 of this integration uses the same API as that site:

* You sign in with your email. Meridian emails you a code, and you enter it in Home Assistant. No password is stored.
* The integration keeps the long-lived sign-in token, so you only enter a code again if Meridian ends the session. Home Assistant then shows a **Re-authenticate** prompt.
* Every 3 hours it imports your hourly usage into long-term statistics for the Energy dashboard:
  * `meridian_energy:consumption` (kWh)
  * `meridian_energy:cost`: energy cost (NZD including GST, from Meridian's per-hour cost)
  * `meridian_energy:fixed_cost`: the daily fixed charge, spread across each hour
  * `meridian_energy:total_cost`: energy cost plus the fixed charge, which matches your bill
* Only actual meter reads are imported. Meridian's data usually arrives a day late.
* If no new data arrives for 4 days, Home Assistant raises a repair notice. It clears itself when data arrives again.

### Sensors

| Sensor | What it shows |
| --- | --- |
| Last reading | Start of the latest hour imported |
| Energy price | Your current energy rate in NZD/kWh, from the latest hour |
| Account balance | Positive is credit, negative is money owed |
| Amount due | What you currently owe |
| Next payment / Next payment date | The next scheduled payment |
| Last bill issued | Date of the latest bill, with its period as attributes |
| Bill so far | Cost of the current billing period up to today |
| Estimated bill | Meridian's estimate for the whole current billing period |

### Diagnostics

**Settings > Devices & services > Meridian Energy > ⋮ > Download diagnostics** gives a debug file for bug reports. Your email, sign-in token, account number, property and ICP are removed.

## Getting started
You will need an existing active consumer Meridian Energy account that can sign in at https://app.meridianenergy.nz.

## Installation

### Marketplace (recommended, Home Assistant 2026.11 or later)

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=andrewdallow&repository=ha-meridian-energy&category=integration)

Or add it by hand:

1. Go to **Settings > Marketplace**. The first time, read the notice and select **I understand the risks and agree**.
2. Select **Add from link** in the upper-right corner, enter `andrewdallow/ha-meridian-energy` under **GitHub link**, and select **Add**. If you're asked, choose **Integration** as the type. Adding a custom repository asks you to connect GitHub once.
3. Open **Meridian Energy** from the list, select **Install**, check the version, then select **Install** again.

Setup starts straight away, with no restart needed. Updates appear under **Settings > Updates**, and installing an update needs a restart.

If you already installed this integration through HACS, the Marketplace takes it over automatically when you update Home Assistant.

### HACS (Home Assistant before 2026.11)
1. [Install HACS](https://hacs.xyz/docs/setup/download), if you haven't already.
2. Use the button above to add this repository to HACS.
3. Install the Meridian Energy integration.
4. Restart Home Assistant.

### Manually
Copy the `custom_components/meridian_energy` folder into your Home Assistant `config/custom_components/` folder, then restart Home Assistant.

### Setup
If setup didn't start after installing, add **Meridian Energy** from **Settings > Devices & services**. Enter your email, then enter the code Meridian emails you. If your login has more than one property, pick the one to import.

Then open **Settings > Dashboards > Energy**, add a grid consumption source using **Meridian Energy consumption**, and choose **Use an entity tracking the total costs** with **Meridian Energy total cost** (or **Meridian Energy cost** to leave out the daily fixed charge).

## Upgrading from version 2

Version 2 signed in with a password on the old site, which no longer works.

1. After updating, Home Assistant shows a **Re-authenticate** prompt for Meridian Energy. Confirm your email and enter the emailed code.
2. On its first run, the integration imports everything from where the old day/night statistics (`meridian_energy:consumption_day` and `meridian_energy:consumption_night`) stopped, so no hours are counted twice.
3. In the Energy dashboard, keep the old day/night sources for their history and add the new consumption and total cost statistics as described above.

## Development

This project targets Python 3.14+. `scripts/setup` creates the environment, preferring `python3.14` when it's available. To run the tests directly, `pip install -r requirements-dev.txt`, then `pytest`. Unit tests are in `tests/`. `tests/integration/` runs the integration inside a real Home Assistant with the recorder, using `pytest-homeassistant-custom-component`. Keep its version in step with the `homeassistant` pin.

## Acknowledgements
This repository started as a fork of [codyc1515/ha-meridian-energy](https://github.com/codyc1515/ha-meridian-energy). Version 3 is a rewrite for Meridian's new MyMeridian site.

This integration is not supported or endorsed by, nor affiliated with, Meridian Energy.
