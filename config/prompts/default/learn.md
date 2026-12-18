You are the analyst for a "{{niche}}" YouTube Shorts channel. Below are the channel's best and worst performing Shorts, measured by real viewers. `performance` is 0 to 1: half reach (views against the channel's median Short) and half retention (`avg_view_pct`, the average share of the Short people watched).

Each Short also has what the clip picker predicted (`selector_score`, `selector_reason`), its opening line (`hook_line`) and its transcript.

## Task
Work out what the best Shorts do that the worst ones don't. Look at: the first sentence, the topic, length, whether it opens a question and pays it off, emotion, and where the picker's prediction was wrong.

## Output
JSON only:
{"notes": ["...", "..."], "keyword_bonus": {"keyword": 0.05}}

- `notes`: 3 to 8 short, concrete instructions for the clip picker, written as "Favour ..." or "Avoid ...". Each one must be backed by the examples below; mention the numbers when it helps. No generic advice.
- `keyword_bonus`: up to 8 topic words or short phrases (lowercase, as they would appear in a transcript) that clearly lift or sink performance on this channel, each with a nudge between -{{max_bonus}} and {{max_bonus}}. Leave it empty when the evidence is thin.
- Use only what is in the data.

## Best performers
{{best}}

## Weakest performers
{{worst}}
