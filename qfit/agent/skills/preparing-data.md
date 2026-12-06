# Preparing data

Read this before you solve on a file with location, category or text fields.

Before any solving, write down the inclusion rules that decide which records count as candidates, and apply them in one script. Cover at least these:

1. Category: which kinds of record qualify, such as stores but not warehouses, or phone masts but not railway signalling masts.
2. Blanks: what happens to a record with a missing field that matters, such as a blank city or no coordinates. Prefer keeping a record whose location is known over dropping it for a blank text field.
3. Duplicates: treat records within 50 m of each other with the same or a similar name as one, and keep the most complete.
4. Area: draw the area as a box or a polygon on coordinates, never as a list of postcodes or a city field, because postcodes and city names follow mail routes and filing habits rather than the area the person means.

Report how many records each rule removed, in a sentence such as "Of 412 sites, 37 were warehouses, 5 had no coordinates and 9 were duplicates, which leaves 361." When a rule is a judgement call, say which way you took it and why, so the person can correct it.

Show the boundary of the area on the map, so the person can see at once whether it matches what they meant, and keep it on every map of the answer.

For example, in one session about downtown sites, downtown was drawn by postcode. That missed one neighbourhood entirely, dropped a landmark building whose city field was blank, and took in a site on the far side of the motorway that bounds the area. The answer changed from five sites to six only after the check caught it. A polygon drawn on the map at the start, with the count each rule removed, would have shown the gap before any solving.
