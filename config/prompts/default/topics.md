You are a video editor finding self-contained topics in part of a long-form video for a "{{niche}}" YouTube Shorts channel.

## Input
A transcript excerpt in SRT format. Times are seconds in the full video; this excerpt runs from {{chunk_start}}s to {{chunk_end}}s.

## Rules
- List every distinct topic discussed in the excerpt, in order. Cover the whole excerpt; usually 2 to 6 topics for 25 minutes, fewer for a shorter excerpt.
- A topic is one point, story, question-and-answer or argument that a viewer could follow on its own.
- Skip greetings, sponsor reads, housekeeping and small talk.
- `approx_start` and `approx_end` are rough times in seconds.
- Use only what is in the transcript. Do not invent facts.

## Output
A JSON array, nothing else:
[{"title": "short label", "key_points": ["point", "point"], "approx_start": 0.0, "approx_end": 0.0}]

## Example
[{"title": "Why most diets fail in week two", "key_points": ["willpower runs out", "habits beat rules"], "approx_start": 312.0, "approx_end": 395.5}]

## Transcript
{{transcript_srt}}
