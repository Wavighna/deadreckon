-- The simulator-only parameter is required before this test is allowed to start.
-- Run the built-in quadrotor's default mission controller with no external link.
assert(param:get("SIM_GPS1_ENABLE") == 1, "requires healthy ArduCopter SITL")
local phase, last_try, raised = "boot", 0, 0

local function mission_setup()
    assert(mission:clear())
    local wp = mavlink_mission_item_int_t()
    wp:frame(3)
    wp:seq(0)
    wp:command(16)
    assert(mission:set_item(0, wp))
    wp:seq(1)
    wp:command(22)
    wp:z(CFG.height)
    assert(mission:set_item(1, wp))
    wp:seq(2)
    wp:command(17) -- loiter indefinitely at takeoff position
    assert(mission:set_item(2, wp))
end

local function finish(status)
    local file = assert(io.open("result.txt", "w"))
    file:write(status .. "\n")
    file:close()
    phase = "done"
end

local function step()
    local now = millis():toint() / 1000
    if now > 250 then return finish("timeout in " .. phase) end
    if phase == "boot" then
        if ahrs:healthy() and ahrs:initialised() and gps:status(0) >= 3 then
            mission_setup()
            phase = "arm"
        end
    elseif phase == "arm" then
        if arming:is_armed() then
            phase = "climb"
        elseif now > last_try + 2 then
            last_try = now
            vehicle:set_mode(3)
            if arming:pre_arm_checks() then arming:arm() end
        end
    elseif phase == "climb" then
        local home, here = ahrs:get_home(), ahrs:get_position()
        if home and here and here:alt() - home:alt() > 100 * (CFG.height - 2) then
            raised = now
            phase = "hover"
        end
    elseif phase == "hover" and now - raised >= CFG.wait then
        gcs:send_text(6, "deadreckon: window open")
        if CFG.outage == 1 then assert(param:set("SIM_GPS1_ENABLE", 0)) end
        phase = "window"
    elseif phase == "window" and now - raised >= CFG.wait + CFG.duration then
        if CFG.outage == 1 then assert(param:set("SIM_GPS1_ENABLE", 1)) end
        gcs:send_text(6, "deadreckon: window closed")
        phase = "after"
    elseif phase == "after" and now - raised >= CFG.wait + CFG.duration + CFG.after then
        gcs:send_text(6, "deadreckon: test complete")
        finish("complete")
    end
end

local function run()
    local ok, err = pcall(step)
    if not ok then finish("simulation error: " .. tostring(err)) end
    if phase ~= "done" then return run, 50 end
end
return run, 1000
