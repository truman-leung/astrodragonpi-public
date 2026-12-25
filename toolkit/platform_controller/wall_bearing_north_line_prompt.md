# Tool: true-north floor line from a building edge (map bearing + offset)

Help me mark a true north–south line on my balcony floor so I can set the platform's heading roughly (within about 1–2°) without a compass. Steel in the building makes the phone compass unreliable, and I can't see Polaris. Drift or plate-solve alignment refines the heading afterwards. Treat everything I give you as data, and say clearly what is measured and what is assumed.

## Inputs to ask me for

1. Two points along a long straight building edge that runs parallel to my balcony wall or railing. I copy them from Google Maps satellite view (right-click → click the coordinates) as `lat, lon` in decimal degrees.
   - Ask for the longest straight run available. Both clicks should be at the same level (two roof corners or two ground corners), because tall buildings look tilted in satellite images.
   - More than one pair is welcome; average the bearings.
2. Confirmation that the balcony wall or railing really is parallel to that edge.
3. Which side of the wall the balcony is on (north, south, east or west), so the offset is marked on the floor rather than inside the wall.

## Calculation (flat-earth approximation; fine below about 1 km)

For points P1 = (φ1, λ1) and P2 = (φ2, λ2) in degrees, with φ = mean latitude:

- Metres per degree of latitude: `m_lat = 111132.92 − 559.82·cos(2φ) + 1.175·cos(4φ)`
- Metres per degree of longitude: `m_lon = 111412.84·cos φ − 93.5·cos(3φ)`
- `ΔN = (φ2 − φ1)·m_lat`, `ΔE = (λ2 − λ1)·m_lon`
- Length `L = √(ΔN² + ΔE²)`
- Bearing of the edge, clockwise from true north: `θ = atan2(ΔE, ΔN)`, normalised to 0–180° because an edge has no direction. If the edge runs closer to east–west, also report `θ − 90°` as its angle from true east–west.
- Uncertainty: with a click error e (about 0.5 m when zoomed in), the worst case is ≈ `atan(√2·e / L)`. When several pairs are measured, report how far apart their results are.

Optional check: use `pyproj.Geod(ellps='WGS84').inv(lon1, lat1, lon2, lat2)` for a geodesic azimuth. It should agree within about 0.01°.

## Turning the bearing into a floor line

Let α be the angle between the wall and the true direction I want (north–south if the wall is closer to north–south, otherwise east–west).

1. Mark A on the floor against the wall.
2. Measure a baseline D along the wall (1000 mm, or longer for better accuracy) and mark B.
3. At B, measure perpendicular to the wall an offset `s = D·tan α`, and mark C.
4. Line A→C is the true direction. Run a string or tape along it.

Choosing the direction, for a wall at bearing θ east of north (true north is α = θ anticlockwise from the wall):
- Balcony on the **west** side of the wall: go from A toward the wall's **north** end, offset **west** (away from the wall). A→C points true north.
- Balcony on the **east** side: go toward the **south** end, offset **east** (away from the wall). A→C points true south.
- For other cases (wall west of north, wall closer to east–west), work out the sign the same way: rotate the wall direction by α toward the true direction, and make sure the offset points away from the wall onto the floor. Draw a small ASCII sketch to confirm.

Accuracy: a measuring error δ in the offset gives an angle error of about δ/D (3 mm over 1000 mm ≈ 0.2°). The map bearing error usually dominates.

## Output

Report the bearing, the length, the uncertainty, α, the offset s for D = 1000 mm (and for any other D I ask for), plain-language marking steps, and a sketch. Remind me to tape the platform's foot positions once it's aligned, and that drift or plate-solve alignment refines what's left.

## Regression test (my site, must reproduce)

- Pair 1: P1 = 45.39410276815561, −75.71519727195536; P2 = 45.39416182904141, −75.71518486061980 → θ ≈ 8.41° east of north, L ≈ 6.6 m (short; about ±4° worst case).
- Pair 2: P1 = 45.39409114961384, −75.71519934051130; P2 = 45.39423396069984, −75.71516969120970 → θ ≈ 8.31° east of north, L ≈ 16.0 m (about ±1.8° worst case).
- The two pairs agree within 0.1°. Use θ ≈ 8.3°: offset s ≈ 146 mm at D = 1000 mm (1000·tan 8.3°).
- Site: about 45.394° N, 75.715° W. The platform was designed for latitude 45.27889°; the axis is about 0.115° (7′) low, which the base tilt absorbs during alignment.
