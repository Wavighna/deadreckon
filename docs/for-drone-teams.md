# For drone teams

You need a Mac or Linux computer and your aircraft's parameter file. Nothing touches
your aircraft, and nothing is uploaded.

1. **Write down what you expect.** Before running anything: will your setup notice a slow GPS drift? How
   far off will it get? What will it do? Without this, nobody can say later what was news.
2. **Run it with your settings.**

   ```
   python -m pip install git+https://github.com/Wavighna/deadreckon.git
   deadreckon ardupilot --vehicle copter --params my.param --mission my.waypoints
   ```

   Then try `--scenario jump` and `--scenario altitude_drift`. Use `--limit` to set the error that would
   be unsafe for the way you fly.
3. **Compare** the report with what you wrote down.
4. **Check the surprise is real.** Run `deadreckon ardupilot --repeat deadreckon-report/report.html --out again`.
   Look at the list of parameters it left out, in case one of them matters to your case.
5. **Tell us**, whichever way it went, by opening a "Test result" issue. "It did exactly what we
   expected" is useful too.

**Before you share a report:** it contains your parameters and your mission's coordinates. Leave out
`--mission` to use the built-in route instead. Don't share `flight.BIN`, which also contains your
computer's name.

If you find a flaw in ArduPilot itself, rather than in a setting you chose, report it to the
[ArduPilot project](https://ardupilot.org/dev/docs/contributing.html) first.
