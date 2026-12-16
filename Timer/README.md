# Timer

A single-page countdown to a time of day: a big ring, hours:minutes:seconds, and a message when it hits zero. It has no dependencies, works offline and switches to dark mode automatically. It uses the device's local time, and once the time passes it rolls over to the same time the next day.

Everything is set in the link:

| Setting | What it does | Default |
|---|---|---|
| `label` | Heading and tab title | `Timer` |
| `time` | `HH:MM`. `1`–`12` shows an AM/PM toggle (your choice is remembered); `0` or `13`–`23` is a fixed 24-hour time | `9:00` |
| `prefix` | Text before the time under the heading | `At` |
| `done` | Message when the countdown ends | `Time's up!` |

```
index.html?label=School+run&time=8:15&prefix=Leave+by&done=Go+go+go!
index.html?label=Standup&time=13:30
```

Open the file directly, or serve the folder (`python3 -m http.server`) and bookmark the link on your phone's home screen.
