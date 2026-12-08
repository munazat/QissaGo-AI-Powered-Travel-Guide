# Demo questions and answers

Answers come from the code on `main`. File paths are under `backend/` unless they start with `frontend/`.

## Chatbot

### 1. Does the chatbot remember previous conversations? How many?

Yes, the last 5 chats per account. Every chat and its messages are stored in the `chat_sessions` and `chat_messages` tables (`app/db/models.py`). `app/api/chat.py` `_trim()` keeps the newest 5 (`KEEP_CHATS = 5`) and deletes the oldest when a sixth one starts. Plans made from a deleted chat are deleted too, unless the user saved them; saved plans stay in the Saved list. `GET /chat/sessions` (`history()`) lists the chats with city and start date, and `GET /chat/sessions/{id}` (`get_session()`) returns the messages and the latest plans. In the app the History button on the chat screen opens this list (`frontend/lib/screens/chat_screen.dart`, `_showHistory()`). Inside one chat the bot remembers every answer, because the preferences are saved after each message.

### 2. Can it understand several requirements in one message?

Yes. `app/agents/intake/extractor.py` `extract_rules()` reads the city, dates, days, group, budget, interests, places to skip, pace, needs, home city ("from Islamabad"), travel mode, fuel type, and what the total should include ("only inside the city", "don't include fuel", "don't include hotels", "only places" for no food). `app/agents/intake/conversation.py` `merge()` applies everything it found, and `clarifier.next_question()` then asks only for what is still missing. Several cities in one message become a multi-city trip (`details.find_cities()`). When an answer is unclear the bot asks the same question again ("Sorry, I did not catch that.") instead of guessing. Tests: `tests/test_chat_choices.py::test_reads_several_details_in_one_message` and `test_one_message_fills_the_chat`.

### 3. Does it generate replies on its own, or use fixed templates? Which parts use the model and which use rules?

The chat replies are fixed templates filled from the data. The questions are in `app/agents/intake/clarifier.py` `ask()` and `details.detail()`, the "Got it: ..." line is `conversation.acknowledge()`, and the summary is `clarifier.summary()`. The model is used in three places, always as a helper. (1) `extractor.extract()` asks Ollama to read long or unusual messages, but rule results always win and the model only fills gaps (`clean_llm()` keeps only valid values). (2) `app/services/plan_text.py` `add_text()` asks it for a short overview of each plan. (3) `app/replanning/interpretation.py` `interpret_changes()` asks it to read a replanning request that the rules could not read, and checks the answer against the plan. Money, times and distances are always computed by code (`app/agents/costs.py`, `scheduling.py`).

### 4. What happens if Ollama is unavailable?

Nothing breaks. `app/services/llm.py` `OllamaLLM` returns `None` on any connection error or timeout, and `NoLLM` is used when `LLM_PROVIDER=none`. The chat then works on rules alone (`extract_rules()`). Plan overviews fall back to the short template `plan_text.template()` after `TEXT_SECONDS` (15 s). Replanning falls back to the rule parser's message with example phrases. All backend tests run with `LLM_PROVIDER=none` (`tests/conftest.py`).

### 5. Why does it not fetch every missing detail or image from Wikipedia directly? What does it do now?

The bundled data in `data/seed/` is downloaded once by `scripts/fetch_wikipedia.py` and checked by the team, which keeps plans fast and works offline. Places that still have no photo or description are filled at plan time by `app/services/wiki_fill.py` `fill_plans()`, which runs next to the hotel and food lookups in `app/api/itineraries.py` `generate()`. It reads the Wikipedia page summary and the photo's author and licence, and keeps a photo only when the licence is known. Answers are cached on disk for 7 days, and all lookups share a 6-second limit (`WIKI_SECONDS`), so a slow or offline Wikipedia never holds up the plan; the place keeps the app's placeholder. It does not fetch everything, because many places have no matching article and live calls on every plan would be slow and could hit rate limits.

### 6. Where do fuel, hotel and food prices come from, and how current are they?

Fuel prices are settings in `app/core/config.py` (`petrol_pkr_per_litre`, `diesel_pkr_per_litre`, `car_km_per_litre`, each with a `*_checked_on` date), with a comment on how to update them from the OGRA notice. The checked dates are empty TODOs until the team gives a date, so the plan says "price date not set" (`costs.fuel()`, `NO_PRICE_DATE`). If diesel has no price, the petrol price is used and the note says so. Hotel and food prices come from `data/seed/cities.csv` (hotel rates per tier, `meal_pp_day`), with `prices_source_url` and `prices_checked_on`. The plan and PDF show them with "~" and say they are estimates (`app/services/price_notes.py` `notes()`). Entry fees come from `data/seed/pois.csv` with a `checked_on` date per place. Nothing is live.

## Dynamic replanning

Replanning lives in `app/replanning/` (parser, service, conversation) and `app/api/replanning.py`. The app first calls `POST /itineraries/{id}/replan/preview`, shows what will change, and saves only after the user taps Apply (`POST /itineraries/{id}/replan`). Each saved change makes a new version that can be restored.

### 7. What does it check before it changes a plan?

`app/replanning/service.py` `apply_change()` refuses to change completed or skipped stops, places that are not in this city, places already in the plan, moves between cities, and removing a day that has progress. `_reschedule()` rebuilds the changed days with opening hours and the day's end time and refuses the change if a stop no longer fits ("These stops no longer fit the day"). `app/api/replanning.py` `_refresh_totals()` recomputes the totals and refuses a change that goes over the budget or the remaining budget. Unclear requests get a question with choices (`ReplanClarification`). Nothing is saved until the user confirms the preview.
Demo: type `remove Lahore Fort on day 1`, look at the preview, then tap Apply.

### 8. Can the user change destination or preferences during the trip?

Destination: not built. A replan can only add places from the same city (`_find_poi()` searches the city of that day), and `MOVE` refuses another city. To plan a new city the user starts a new chat ("I want a new plan for Hunza" after a plan does this, `conversation.wants_new_plan()`). Some preferences can change: the budget, what the total includes (fuel, travel, hotels, `ChangeKind.UPDATE_COSTS`), a later start, tiredness and weather (`parser._context()`).
Demo: type `do not include fuel`, then `I am tired`.

### 9. Does it keep activities already completed?

Yes. Completed and skipped stops are stored in the plan's `execution` data (`PUT /itineraries/{id}/progress`, `update_progress()`). `apply_change()` will not remove or move them, `_reschedule()` keeps them in place as "locked", and a day with progress cannot be removed. The preview dialog says "Completed stops stay locked."
Demo: mark the first stop done in the plan, then type `clear stops on day 1`; the done stop stays.

### 10. What happens if it starts raining during the trip?

The user tells it ("there is rain on day 1"); `parser._context()` reads this as `weather: rainy`, and `apply_change()` marks that day as rainy and reorders it. `GET /itineraries/{id}/weather-suggestions` (`weather_suggestions()`) lists outdoor stops on rainy days with an indoor place from the same city to swap in. It does not fetch a new forecast during the trip; the forecast is taken once when the plan is made.
Demo: type `It is raining on day 1`, then open weather suggestions.

### 11. What if the user spends more time at an attraction than planned? How is that measured?

It is not measured automatically. The user says the time ("it is 3 pm") or "we are running late", or the app sends `current_time` with progress. `_reschedule()` then starts the rest of the day from that time, and if stops no longer fit it says which ones so the user can remove one. There is no timer or GPS check of how long someone stayed.
Demo: type `It is 4 pm on day 1`.

### 12. What if the user suddenly wants another location?

They can add a place from the same city by name or by type: "add a museum on day 2" or "add Shalimar Gardens on day 1" (`ChangeKind.ADD`, `service._find_poi()`). The day is rebuilt and the cost updated, and the preview shows it first. A place from another city or outside the catalog is refused ("not available in this city").
Demo: type `add a museum on day 2`.

### 13. What if a hotel or restaurant becomes unavailable?

Not built in replanning. Each plan already lists up to 5 hotels and 3 food places per day from OpenStreetMap (`app/services/plan_extras.py` `add_extras()`), so the user can pick another from the list, but a replan request cannot swap the named hotel or restaurant. When the map service is down, the plan says "Hotel and food suggestions are not available right now." Meal places are checked before they go in: not more than 30 km from the previous stop, valid fields, and no repeats in a day (`app/agents/validator.py` `meal_problems()`).
Demo: none; show the Hotels list under a plan.

### 14. What if the user changes the budget midway?

"I have Rs 20,000 left" becomes `ChangeKind.UPDATE_BUDGET` (`parser._parse_part()`). It is stored as the remaining budget, and every later change is checked against it in `_refresh_totals()`: "That change needs Rs X, but only Rs Y remains." Places already planned are not removed on their own; the user removes what they want.
Demo: type `I have Rs 20,000 left`, then `add a museum on day 2`.

### 15. What if the user wants to add a day?

Not built for replanning. The parser supports shortening a trip ("shorten the trip to 2 days", `SHORTEN_TRIP`) but not adding a day; "add a day" is read as a place name and is refused. In the chat, before the plan, "Add a day" is offered when a one-day trip has a long drive (`details.detail("long_drive")`), and any change of days can be made in the chat before creating plans.
Demo: type `shorten the trip to 1 day` to show the supported direction.

### 16. Which constraints does replanning consider?

Opening hours and the latest end of the day (`scheduling.layout_day()`, `DAY_LIMIT`), travel time between stops, completed and skipped stops, weather (outdoor places later on hot days, indoor on rainy days), the city of each day in multi-city trips, the budget or remaining budget, the current time and location when shared, tiredness (later start), and the existing lunch and dinner places. Costs follow the same lines as the plan, including what the user left out (`cost_choices` in the plan).
Demo: type `It is 2 pm on day 1 and I am tired`.

### 17. Does it avoid recommending places already visited?

Yes, for places in the plan. `service._find_poi()` skips places already in the itinerary, `apply_change()` refuses to add a place that is already there, and `weather_suggestions()` suggests only places not already scheduled. It does not know about places the user visited on other trips.
Demo: type `add Lahore Fort on day 2` when Lahore Fort is already in the plan.

### 18. Does it use live weather or other external API data?

Yes, all free. Weather: Open-Meteo forecast for dates within the forecast range, otherwise a seasonal estimate from `data/seed/climate.csv` (`app/services/weather.py` `get_forecast()`; the plan shows the source). Hotels and food: OpenStreetMap Nominatim with a 7-day disk cache (`app/services/nearby.py`, `osm.py`). Missing photos and text: Wikipedia (`wiki_fill.py`). Road distances come from a table made once with OSRM (`scripts/fetch_distances.py`). Replanning itself uses the stored plan and catalog and does not call these services again.
Demo: open a plan and look at the weather source under the days.

## Known limits

| Area | Limit | What happens instead |
|---|---|---|
| Prices | Fuel, hotel, food and fee prices are not live | Fixed values with checked dates; fuel date shows "price date not set" until the team sets it |
| Fuel | Diesel price not set yet | Petrol price used, and the note says so |
| Chat model | Replies are templates; the model only helps read messages | Works fully with `LLM_PROVIDER=none` |
| Chat history | Only the last 5 chats are kept | Older chats and their unsaved plans are deleted; saved plans stay |
| Replanning | No change of destination, no adding a day | Start a new chat; the trip can only be shortened |
| Replanning | Cannot swap the named hotel or restaurant | Pick another from the lists under the plan |
| Replanning | No live weather or opening-hours check during the trip | User reports rain or time; the forecast is from plan time |
| Replanning | Time spent at a place is not measured | User sends the current time or "running late" |
| Replanning | Rebuilt days use the city's local fare per km and the normal day start, not the drive window from the home city | Totals still follow the plan's cost choices |
| Drive time | Long drives use the road table's hours, not live traffic | One-day trips over 6 hours of driving get a warning and a choice |
| Meal stops | Only cities in the catalog can be meal-stop cities | Otherwise a food place near the halfway point, or none |
| Hotels and food | Depend on OpenStreetMap; prices are per-city estimates | Plan says suggestions are not available when the service is down |
| Photos | Wikipedia fill-in needs internet on the first plan for a place | Placeholder image; next plan uses the cache |
| Places | Only the cities and places in `data/seed/pois.csv` | Other cities are refused with the list of supported ones |
