# QissaGo: Expected App Behaviour

This document describes the user-facing behaviour the current code is intended to provide. It separates implemented behaviour from the limits of the current catalogue and language understanding. It is a product and verification reference, not a claim that every free-form sentence or every real-world price is understood perfectly.

## 1. Product goal and user journey

QissaGo helps a traveller describe a trip, review a small set of itinerary choices, inspect a day-by-day plan, and change that plan through a conversational replanner. The user should be able to see proposed changes before saving them, see an applied change immediately in the open itinerary, and compare or restore earlier saved versions from the app.

Expected journey:

1. The traveller starts a trip chat and describes whatever they already know, in one message or across turns.
2. QissaGo extracts details it can ground, keeps unrelated information for later interpretation, and asks only for a missing or ambiguous detail needed to proceed. The user can answer the question, correct a prior detail, or provide multiple details together.
3. Before generation, QissaGo summarizes the trip so the traveller can correct it.
4. The planner returns the available distinct itinerary options, with day plans, estimated costs, route context, weather notes, and fit notes.
5. The traveller opens an option, checks route and cost detail, saves it if desired, and can mark stops visited or skipped.
6. From the itinerary itself, the traveller can update the plan conversationally, review a preview, apply it, see the changed plan immediately, and open plan history to compare or restore a saved snapshot.

## 2. Initial trip-planning conversation

### Information the intake can collect

The intake and its structured preference model support these trip details:

- Destination city and, where supported, a multi-city route.
- Departure/current city and current GPS coordinates when the user shares device location.
- Start date, number of days, party type and number of travellers.
- Total PKR budget, pace, requested interests and categories to avoid.
- Food/cuisine preference and whether food should be included in the cost estimate.
- Travel mode and cost-scope choices such as whether travel, fuel, accommodation, and food count in the total.
- Hotel tier and other planning preferences represented by the intake schema.

A traveller can combine these in ordinary prose, for example:

- “We’re 6 people, leaving Islamabad Friday for Lahore for 3 days, around Rs 90,000 total. We like Chinese food and museums; keep the pace relaxed.”
- “A weekend in Karachi for two, mostly indoor and historical places. Don’t include hotel costs.”
- “Plan 4 days starting from where I am, with nature and local food, under 120k.”
- “Actually make that five people, start next Monday, and include fuel.”

Those are examples of intended forms, not required templates. The extraction code combines deterministic rules with an optional local Ollama model. Rules remain active without the model; extracted values are checked against supported cities, interests, dates and allowed ranges. The model fills gaps and does not set the prices. If it cannot classify a sentence, QissaGo should preserve the active question and ask for the relevant field rather than silently treating an unrelated answer as “Anything”.

### Conversation boundaries

- Suggestions are aids; a traveller can type their own city, number, date, preference, correction or a complete trip description.
- “Anything” is a valid answer to the interests question. It means no category filter, not that a city, date, or food question is answered.
- Free-form food names such as Chinese or Thai can be stored as cuisine preferences. Whether matching nearby/meal data exists is a separate data-availability question.
- Sightseeing matching is grounded in the seeded interest tags and place catalogue. Arbitrary topics can be understood as text, but the planner cannot invent a verified place record, price, opening schedule, or coordinate for a topic absent from that catalogue.
- If a city cannot be matched to the supported city catalogue, the bot should ask for a supported destination or explain the limitation. It must not silently substitute a different city.
- The app can use the local model when configured and running. With `LLM_PROVIDER=none`, or if Ollama is unavailable, the rule-based extractor still works for patterns it recognizes; broad, indirect language can be less reliable. The LLM is not a general guarantee of perfect natural-language understanding.

## 3. Initial itinerary generation and estimates

The planner builds schedules from the configured city, POI, interest, travel, accommodation and meal data. The scheduling and cost agents decide route order, timing, suitability and totals; the language model does not calculate money. Plans show the estimated breakdown and notes about assumptions or dropped places.

The backend creates candidate styles (such as balanced, saver and discovery) and removes duplicate sightseeing routes where distinct routes are available. If only one route fits, the user should see one route rather than three copies with different labels. The current implementation may still report that options differ only in hotel or pace when there is just one route; do not represent those as different sightseeing itineraries.

Costs are estimates, not live quotes. They depend on the seeded rates, trip settings, route distance data and selected cost scope. A missing route distance or absent price data limits what can be calculated. The app should say which amount was estimated and which categories were excluded, and should not present estimates as guaranteed vendor prices.

### Shared taxi/car calculation

Shared taxi and own-car costs are calculated per vehicle, not multiplied by every passenger as if everyone hired a separate taxi. The current capacity assumption is at most four travellers per car/taxi:

- 1–4 travellers: 1 vehicle.
- 5–8 travellers: 2 vehicles.
- 9–12 travellers: 3 vehicles.

For an intercity taxi, the fare estimate uses the round-trip road distance × taxi rate × required vehicle count. Local city taxi legs use the same required-vehicle count. Bus fares are per passenger. A hired jeep uses a separate five-person capacity rule. These are planning assumptions; actual provider seating, luggage capacity and quotes can differ and the user-facing estimate should make its assumptions clear.

## 4. Itinerary detail screen

The selected itinerary should show its city and dates, daily stop order and timing, travel legs, estimated cost totals and cost breakdown, weather notes, place detail, map links, hotels/food recommendations where data is available, and fit/price notes. The traveller can:

- Switch between trip days.
- Open map/directions and place information.
- Save or remove the itinerary from saved trips.
- Mark a stop as visited or skipped; progress and remaining budget should then reflect the changed trip state.
- Share current location for the relevant day when location access is granted. Permission denial, unavailable GPS, or a location outside the supported city radius must leave the itinerary intact and explain what could not be done.
- Open **Update plan** to request changes.
- Open **Plan history** to compare a prior snapshot with the active plan or restore it. Restore creates a new current version and keeps the plan being replaced in history.

Applying an update from the replanner should update this screen in memory immediately. The user should not need to refresh, leave the page, or reopen the itinerary to see the applied result.

## 5. Dynamic replanning: interaction contract

The replanner accepts typed natural-language requests and direct stop/day controls. It must not require exact capitalization, internal place IDs, or one magic phrase. It uses normalized name matching, phrase/rule interpretation and a constrained conversational model fallback. When it cannot safely tell what the traveller means, it asks a focused clarification and leaves the saved plan unchanged. A failed request should display the useful backend reason directly; a generic “I could not apply that request” wrapper must not hide the actual explanation.

The normal flow is:

1. The traveller enters one or more changes, possibly in one sentence.
2. QissaGo resolves them against this itinerary and the supported city/place catalogue. It asks which stop/day only when there is a real ambiguity.
3. It validates timing, route, visit status, day count and cost impact, then returns a preview and a readable change summary.
4. The traveller applies or edits the request. Nothing is saved merely because a preview was shown.
5. Apply saves a version and returns the new plan. The open UI updates immediately.

If another client changes the itinerary after the preview was made, applying a stale preview is rejected; the app must ask the traveller to preview the change again against the current plan.

## 6. Changes currently represented by replanning

The change contract and handlers cover the following categories (a sentence may combine several compatible edits):

### Stops and daily schedule

- Remove a named or approximate stop, by day or when unique across the trip.
- Remove/clear all stops from one or more days; shorten the trip by removing trailing days.
- Add a named catalogue place, an interest/category, or a general request for another place.
- Move a stop to another day, or change which day it belongs to.
- Change the starting or finishing stop for a day.
- Change visit duration, delay the day/start later, or start earlier to make more room.
- Request an indoor replacement, lighter day, or weather-aware change when applicable.
- Mark stops visited or skipped, preserving completed/skipped stops from accidental replanning edits.

### Trip settings and route

- Set or adjust trip length within the supported range.
- Change the number of travellers or add/remove a stated number.
- Set or raise/lower the total budget.
- Change the destination, add/remove a city in a multi-city route, set departure city, or set arrival city.
- Change free-text food preference; include or exclude food from the cost scope.
- Change supported interest categories and trip-cost inclusion choices (travel, own-car fuel, lodging, food).
- Route the current day from shared coordinates, subject to the live-location and in-city checks.

Examples of varied phrasing to exercise include:

- “Drop the fort tomorrow; we’ve already been there.”
- “Could we fit one more stop into day 2?”
- “Add another place, preferably indoors.”
- “Make the trip one day shorter and remove the last day.”
- “We’re six now, not four. Please recalculate transport and rooms.”
- “Increase our overall cap by 15,000 rupees.”
- “Switch the start city to Murree and finish in Islamabad.”
- “We want two days in Hyderabad after Karachi.”
- “I’m vegetarian now; focus more on food and historical places.”
- “Leave the hotel out of the budget total.”
- “We have reached the first stop; mark it visited and start the rest from my location.”
- “Rain is expected, replace outdoor stops with indoor choices.”

Examples do not imply arbitrary external destinations or unsupported venues can be added. A named stop must resolve to the catalogue for that city. If the text does not specify the target day/stop and context cannot resolve it uniquely, QissaGo should ask; it must not guess and mutate the itinerary.

## 7. Budget and schedule safety

- Removing a stop/day, reducing stay duration, or otherwise reducing the total must not be rejected on the grounds that the previous plan exceeded budget. Budget rejection applies to an increase in estimated cost beyond the applicable trip/remaining budget.
- Cost increases are checked against remaining budget so successive edits cannot each spend the same balance.
- Group size changes must recalculate shared transport, accommodation rooms, per-person food and entry costs, and other affected costs.
- A requested stop that cannot fit the day should not be appended blindly. The replanner may reschedule the day and reconnect adjacent-day routes. If no safe schedule fits, it should explain the blocking time/route and keep the plan unchanged.
- City/day changes must recalculate the days assigned to each city and route transitions. A requested departure/arrival city must be catalogue-backed and route data must be available for distance-based estimates.
- A route starting from current coordinates is only applied when the user shares valid coordinates and the location is within the supported distance from the itinerary city. Location is not inferred from the typed words “here” alone.
- Completed and skipped stops are protected from ordinary schedule edits. A traveller must explicitly change progress state before the system can treat them as upcoming again.

## 8. Plan versions, compare and restore

Every successfully applied replan and restore preserves the previous plan snapshot in the itinerary’s version history. The **Plan history** screen is reachable from the itinerary detail screen. Each entry shows its version, request reason and timestamp. Compare shows the saved version and current plan totals/day counts/stops by day. Restore asks for confirmation, restores the selected snapshot as a new version, and refreshes the itinerary detail view immediately.

A preview is not a version. Failed changes are not versions. History is private to the itinerary owner. Older snapshots without preference metadata should still be restored with the best available itinerary preferences.

## 9. Supporting app surfaces

- Chat sessions can be resumed from chat history; recent generated itineraries and saved itineraries have separate app surfaces.
- “All options” returns to the options for that generated batch.
- The app has place detail/narration and heritage content surfaces; these are not replanning inputs and should not be confused with the trip planner’s catalogue.
- Nearby hotels/food and map links are auxiliary discovery data. They do not automatically become itinerary stops unless a valid catalogue place is selected and added.

## 10. Known limits and expected failure behaviour

- The planner is only as complete as its seeded city and POI data. “Every Pakistani city” means every city in the current catalogue, not all settlements in Pakistan. New city coverage requires verified coordinates, travel data, prices and place records.
- Interest tags are a finite vocabulary. A novel preference can be collected as language, but exact matching needs corresponding tags/places in the catalogue. A cuisine preference does not guarantee that every venue serves that cuisine.
- Natural language support is broad but not unlimited. The local model may be unavailable, may time out, or may return no valid structured answer. Rule-based interpretation remains; ambiguous or unsupported requests must get a specific explanation, not fabricated success.
- Times, opening hours, road routes, taxi capacity/prices, hotel rates, meal costs and weather can be incomplete, stale, estimated or unavailable. The app should surface data source/assumptions when available.
- A multi-edit request is atomic: if any requested change is invalid, none of its edits should be persisted. The user can split or clarify the request.
- If no unused place can fit the requested day, report that schedule constraint. Do not silently claim that a new stop was added.
- City changes outside the catalogue, unsupported activity booking, live taxi reservations, live vendor pricing, and arbitrary user-authored POI creation are not current capabilities.

## 11. High-value verification checklist

### Initial trip conversation

- Provide all known details in one paragraph; verify the summary preserves city, date, days, group count, total budget, interests, cuisine and cost scope.
- Give a city while the bot asks for food or interests; verify it updates the city without marking the unrelated question answered.
- Say “Anything” for interests, then give food preference later; verify those remain separate fields.
- Use an uncatalogued city, misspelled known city, relative date, currency such as “1.2 lakh”, and an indirect preference; verify grounded clarification rather than silent substitution.
- Test local-model enabled, model unavailable, and rules-only configuration.

### Generated plans and estimates

- Compare sightseeing stops for all presented options; verify duplicate routes are deduplicated and one available route is not displayed as three choices.
- Test under-budget, exactly-at-budget and over-budget trips.
- For taxi group sizes 1, 4, 5, 6, 8 and 9, verify respectively 1, 1, 2, 2, 2 and 3 taxis and a shared fare per vehicle. Compare bus fare, which scales per passenger.
- Verify disabled cost categories really leave the total and explanatory breakdown consistent.

### Replanning conversation and scheduling

- Try case/punctuation variants, approximate stop names, IDs, a stop name shared by multiple days, ordinals, and an ambiguous name; verify match or clarification without a wrong edit.
- Try “change start location to Murree”, “add one more place”, multiple edits in one sentence, unrelated text, a correction during a clarification, and a selected day.
- Remove a stop/day from an over-budget plan; confirm lower cost is not rejected as overspending. Then add a cost-increasing stop beyond remaining budget and confirm a clear rejection.
- Test adding an unused known stop that fits, one that does not fit, “somewhere new”, and a catalogue-exhausted day. Verify no false success.
- Shorten to one day, extend by one day, alter a multi-city distribution, change departure/arrival city, increase/decrease group size, raise/lower budget, and change food/interests/cost scope.
- Verify adjacent-day route order remains plausible after a day or stop edit; test completed/skipped stops and attempts to remove them.
- Share a valid location in-city, deny permission, use out-of-city coordinates, and request location without selecting the intended day.
- Preview, cancel, apply, navigate back, and confirm the itinerary is already updated. Change the plan from another client after preview and verify stale-preview protection.

### Version history

- Apply two changes and verify both prior snapshots can be compared against the current plan.
- Compare a saved version with additions, removals, day-count changes and cost changes.
- Cancel restore; then confirm restore creates a new version, preserves the replaced plan, and refreshes the open itinerary.
- Open history on a plan with no edits and confirm an understandable empty state.

### Supporting surfaces

- Save/unsave, resume chat, open all options, open map/place details, and load nearby data; verify failures in optional external services do not corrupt or reset the itinerary.
