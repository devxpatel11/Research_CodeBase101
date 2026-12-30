# Labeling rules

Each `##` line describes one public contract lot: number, [purchase category], title || description.
Each line below it is one firm: item code, name | registered activity (French NAF class).

Question: could this firm do or supply what the lot asks for, judging only from its name and registered activity?

- `2`: the registered activity (or an unambiguous name) covers the main work or goods.
- `1`: a related activity, or one that covers only part of the lot.
- `0`: unrelated.
- `U`: the name and the activity do not say (for example a holding or head office with an uninformative name).

If the category and the title disagree, go by the title and description. Do not consider place, size, price, or legal
eligibility. Public buyers and firms from another trade are `0`. Do not look anything up.
