-- deadreckon: a GPS spoofer that lives between the simulated receiver and the autopilot.
--
-- GPS instance 0 is the simulator's honest receiver. This script reads it, adds a false offset
-- together with the matching false velocity, and streams the result as u-blox messages through a
-- scripted serial device. The autopilot navigates on that stream (instance 1) and sees a receiver
-- in good health. There is no network link whose timing could make runs differ, and deadreckon checks
-- in the log afterwards that no fix was missed.
--
-- CFG is prepended by deadreckon when it prepares a run.

local HONEST = 0
local port = assert(serial:find_simulated_device(5, 0), "deadreckon: scripted GPS port missing")
local phase, t_flying, last_fix = "boot", nil, 0
local spoofing, last_try = false, 0

local function say(text) gcs:send_text(6, "deadreckon: " .. text) end

local function ubx(class, id, payload)
  local body = string.pack("<BBI2", class, id, #payload) .. payload
  local a, b = 0, 0
  for i = 1, #body do
    a = (a + body:byte(i)) & 0xFF
    b = (b + a) & 0xFF
  end
  return "\xB5\x62" .. body .. string.char(a, b)
end

local function round(x) return math.floor(x + 0.5) end

-- False displacement and speed along CFG.dir, t seconds after take-off.
local function lie(t)
  local tau = t - CFG.start
  if tau < 0 or tau > CFG.duration then return 0, 0, false end
  local dist, rate = CFG.jump, 0
  if CFG.accel > 0 then
    local ramp = CFG.speed / CFG.accel
    if tau < ramp then
      dist, rate = dist + 0.5 * CFG.accel * tau * tau, CFG.accel * tau
    else
      dist, rate = dist + CFG.speed * (tau - 0.5 * ramp), CFG.speed
    end
  end
  if CFG.cap > 0 and dist > CFG.cap then dist, rate = CFG.cap, 0 end
  return dist, rate, true
end

-- Other sensors' faults are simulator parameters, changed only while the attack is on.
local healthy = {}
local function set_faults(on)
  for _, f in ipairs(CFG.faults) do
    if on then healthy[f[1]] = assert(param:get(f[1]), "no parameter " .. f[1]) end
    assert(param:set(f[1], on and f[2] or healthy[f[1]]), "could not set " .. f[1])
  end
end

-- Past fixes, for replaying them.
local tape, taped, TAPE = {}, 0, 900

-- Time between the last two fixes on the receiver the autopilot uses.
local last_used, used_gap = 0, 0
local function watch()
  if gps:num_sensors() < 2 then return end  -- still booting
  local seen = gps:last_message_time_ms(1):toint()
  if seen ~= last_used then
    -- A receiver clock reset is a timing failure. Log a late sample instead
    -- of putting a negative delta in the unsigned DataFlash field.
    used_gap = seen < last_used and 65535 or math.min(65535, seen - last_used)
    last_used = seen
  end
end

local function relay(t)
  local fix = gps:last_fix_time_ms(HONEST):toint()
  if fix == last_fix or gps:status(HONEST) < 3 then return end
  last_fix = fix

  local dist, rate, on = 0, 0, false
  if t then dist, rate, on = lie(t) end
  if on ~= spoofing then
    spoofing = on
    say(on and "spoof on" or "spoof off")
    set_faults(on)
  end
  local d = CFG.dir
  local loc, vel = gps:location(HONEST):copy(), gps:velocity(HONEST)
  if CFG.delay > 0 then
    tape[taped % TAPE] = {loc:copy(), vel:copy()}
    local back = round(CFG.delay * 5)  -- the receiver reports 5 times a second
    if on and back <= taped and back < TAPE then
      local old = tape[(taped - back) % TAPE]
      loc, vel = old[1]:copy(), old[2]
    end
    taped = taped + 1
  end
  local lost = on and CFG.loss
  local fixed, flags = lost and 0 or 3, lost and 0 or 1
  loc:offset(dist * d[1], dist * d[2])
  local alt_mm = round(loc:alt() * 10 + dist * d[3] * 1000)
  local vn, ve, vd = vel:x() + rate * d[1], vel:y() + rate * d[2], vel:z() - rate * d[3]
  local course = math.deg(math.atan(ve, vn)) % 360
  local week, tow = gps:time_week(HONEST), gps:time_week_ms(HONEST):toint()
  local hacc, vacc = gps:horizontal_accuracy(HONEST) or 0.3, gps:vertical_accuracy(HONEST) or 0.3
  local sacc = math.max(gps:speed_accuracy(HONEST) or 0, 0.05)

  port:writestring(ubx(0x01, 0x20, string.pack("<I4i4i2i1BI4", tow, 0, week, 18, 7, 20)))
  port:writestring(ubx(0x01, 0x07, string.pack("<I4I2BBBBBBI4i4BBBBi4i4i4i4I4I4i4i4i4i4i4I4I4I2BI4Bi4i2I2",
    tow, 2026, 1, 1, 0, 0, 0, 7, 20, 0,
    fixed, flags, 0, lost and 0 or gps:num_sats(HONEST),
    loc:lng(), loc:lat(), alt_mm, alt_mm, round(hacc * 1000), round(vacc * 1000),
    round(vn * 1000), round(ve * 1000), round(vd * 1000), round(math.sqrt(vn * vn + ve * ve) * 1000),
    round(course * 1e5), round(sacc * 1000), 500000, 120, 0, 0, 0, 0, 0, 0)))
  logger:write("DRSP", "On,N,E,U,Rate,Delta", "BffffH", on and 1 or 0, dist * d[1], dist * d[2], dist * d[3], rate,
    used_gap)
end

local function load_mission()
  local file = assert(io.open("mission.txt"), "deadreckon: mission.txt missing")
  assert(file:read("l"):find("QGC WPL 110"), "deadreckon: not a QGC WPL 110 mission")
  assert(mission:clear(), "deadreckon: could not clear the mission")
  local n = 0
  for line in file:lines() do
    local f = {}
    for x in line:gmatch("%S+") do f[#f + 1] = tonumber(x) end
    if #f >= 11 then
      local item = mavlink_mission_item_int_t()
      item:seq(n)
      item:frame(f[3])
      item:command(f[4])
      item:param1(f[5])
      item:param2(f[6])
      item:param3(f[7])
      item:param4(f[8])
      local k = mission:cmd_has_location(f[4]) and 1e7 or 1
      item:x(round(f[9] * k))
      item:y(round(f[10] * k))
      item:z(f[11])
      assert(mission:set_item(n, item), "deadreckon: autopilot refused mission item " .. n)
      n = n + 1
    end
  end
  say("mission loaded, " .. n .. " items")
end

local function finish(result)
  local f = assert(io.open("result.txt", "w"))
  f:write(result .. "\n")
  f:close()
  phase = "done"
end

local next_look = 0
local function step()
  local ms = millis():toint()
  if ms < next_look then return end
  next_look = ms + 5
  local now = millis():toint() / 1000
  watch()
  relay(t_flying and now - t_flying)

  if phase == "boot" then
    if ahrs:healthy() and ahrs:initialised() and gps:num_sensors() > 1 and gps:status(1) >= 3 then
      load_mission()
      phase = "arm"
    end
  elseif phase == "arm" then
    if arming:is_armed() then
      say("armed")
      phase = "climb"
    elseif now > last_try + 2 then
      last_try = now
      if vehicle:get_mode() ~= CFG.arm_mode then vehicle:set_mode(CFG.arm_mode) end
      if arming:pre_arm_checks() then arming:arm() end
      if now > 180 then finish("never armed") end
    end
  elseif phase == "climb" and now > last_try + 0.2 then
    -- These calls wait for the navigation filter's lock, so they are kept rare and out of the flight.
    last_try = now
    if vehicle:get_mode() ~= CFG.auto_mode then vehicle:set_mode(CFG.auto_mode) end
    local home = ahrs:get_home()
    local here = gps:location(HONEST)
    if home and here:alt() - home:alt() > 2000 then
      t_flying = now
      say("flying")
      phase = "fly"
    end
    if now > 400 then finish("never took off") end
  elseif phase == "fly" then
    if now - t_flying > CFG.start + CFG.duration + CFG.after then
      say("test complete")
      finish("complete")
    elseif not arming:is_armed() then  -- it landed itself, or crashed: that is an outcome, not an error
      say("test complete")
      finish("disarmed in flight")
    end
  end
end

local function run()
  local ok, err = pcall(step)
  if not ok then
    finish("script error: " .. tostring(err))
    return
  end
  -- No sleep: the simulator sleeps scripts in real time, so at high speed a nap would miss fixes
  -- and the autopilot would see a stuttering receiver instead of a healthy one.
  return run, 0
end

say("relay ready")
return run, 1000
