// deadreckon: the simulated GPS receiver, and the director of the flight.
//
// This is an external PX4 module: it is compiled next to PX4's source, which stays exactly as released.
// It replaces PX4's own `sensor_gps_sim` (same rate, same noise), so that the autopilot has one receiver,
// that receiver looks healthy, and it can be made to lie. It also loads the mission, arms, and ends the
// test. Everything runs on simulated time, on a work queue the simulator waits for, so results do not
// depend on how fast the computer is.
//
// Nothing here touches a radio. It edits numbers inside a simulation.
//
// Reads deadreckon.cfg ("key value..." lines) and mission.txt ("command latitude longitude height
// param1 param2" lines) from the working directory. Writes result.txt.

#include <math.h>
#include <stdio.h>
#include <string.h>

#include <drivers/drv_hrt.h>
#include <drivers/drv_sensor.h>
#include <dataman_client/DatamanClient.hpp>
#include <lib/drivers/device/Device.hpp>
#include <lib/geo/geo.h>
#include <lib/parameters/param.h>
#include <navigator/navigation.h>
#include <px4_platform_common/log.h>
#include <px4_platform_common/module.h>
#include <px4_platform_common/px4_work_queue/ScheduledWorkItem.hpp>
#include <systemlib/mavlink_log.h>
#include <uORB/Publication.hpp>
#include <uORB/PublicationMulti.hpp>
#include <uORB/Subscription.hpp>
#include <uORB/topics/debug_vect.h>
#include <uORB/topics/home_position.h>
#include <uORB/topics/mission.h>
#include <uORB/topics/sensor_baro.h>
#include <uORB/topics/sensor_gps.h>
#include <uORB/topics/sensor_mag.h>
#include <uORB/topics/vehicle_command.h>
#include <uORB/topics/vehicle_global_position.h>
#include <uORB/topics/vehicle_local_position.h>
#include <uORB/topics/vehicle_status.h>

using namespace time_literals;

static constexpr int kMaxFaults = 6;
static constexpr int kMaxReplay = 8 * 180;  // three minutes at 8 Hz

struct Config {
	float dir[3] {0, 1, 0};  // north, east, up
	float jump{0}, accel{0}, speed{0}, cap{0};
	float start{90}, duration{240}, after{60};
	float delay{0};          // replay: output the fix from this many seconds ago
	int loss{0};             // no fix at all
	unsigned seed{1};
	int faults{0};           // parameters to change while the attack is on
	char fault_name[kMaxFaults][20] {};
	float fault_value[kMaxFaults] {};
};

class DeadreckonGps : public ModuleBase<DeadreckonGps>, public px4::ScheduledWorkItem
{
public:
	DeadreckonGps() : ScheduledWorkItem(MODULE_NAME, px4::wq_configurations::nav_and_controllers) {}
	~DeadreckonGps() override { delete[] _tape; }

	static int task_spawn(int argc, char *argv[])
	{
		DeadreckonGps *instance = new DeadreckonGps();

		if (instance && instance->configure()) {
			_object.store(instance);
			_task_id = task_id_is_work_queue;
			instance->ScheduleOnInterval(125_ms);  // 8 Hz, as PX4's own simulated receiver
			return PX4_OK;
		}

		delete instance;
		return PX4_ERROR;
	}

	static int custom_command(int argc, char *argv[]) { return print_usage("unknown command"); }

	static int print_usage(const char *reason = nullptr)
	{
		if (reason) { PX4_WARN("%s", reason); }

		PRINT_MODULE_USAGE_NAME("deadreckon_gps", "system");
		PRINT_MODULE_USAGE_COMMAND("start");
		PRINT_MODULE_USAGE_DEFAULT_COMMANDS();
		return 0;
	}

private:
	enum class Phase { Boot, Arm, Climb, Fly, Done } _phase{Phase::Boot};

	bool configure()
	{
		FILE *f = fopen("deadreckon.cfg", "r");

		if (!f) { finish("deadreckon.cfg is missing"); return false; }

		char line[160], key[32], word[24];
		float a, b, c;

		while (fgets(line, sizeof(line), f)) {
			if (sscanf(line, "%31s", key) != 1) { continue; }

			if (sscanf(line, "fault %19s %f", word, &a) == 2) {
				if (_cfg.faults < kMaxFaults) {
					strncpy(_cfg.fault_name[_cfg.faults], word, sizeof(_cfg.fault_name[0]) - 1);
					_cfg.fault_value[_cfg.faults++] = a;
				}

			} else if (sscanf(line, "dir %f %f %f", &a, &b, &c) == 3) {
				_cfg.dir[0] = a; _cfg.dir[1] = b; _cfg.dir[2] = c;

			} else if (sscanf(line, "%*s %f", &a) == 1) {
				if (!strcmp(key, "jump")) { _cfg.jump = a; }
				else if (!strcmp(key, "accel")) { _cfg.accel = a; }
				else if (!strcmp(key, "speed")) { _cfg.speed = a; }
				else if (!strcmp(key, "cap")) { _cfg.cap = a; }
				else if (!strcmp(key, "start")) { _cfg.start = a; }
				else if (!strcmp(key, "duration")) { _cfg.duration = a; }
				else if (!strcmp(key, "after")) { _cfg.after = a; }
				else if (!strcmp(key, "delay")) { _cfg.delay = a; }
				else if (!strcmp(key, "loss")) { _cfg.loss = (int)a; }
				else if (!strcmp(key, "seed")) { _cfg.seed = (unsigned)a; }
				else { finish("unknown setting in deadreckon.cfg"); fclose(f); return false; }
			}
		}

		fclose(f);
		_rng = 0x9E3779B97F4A7C15ull ^ ((uint64_t)_cfg.seed * 0xBF58476D1CE4E5B9ull);

		if (_cfg.delay > 0) { _tape = new sensor_gps_s[kMaxReplay]; }

		return true;
	}

	// Unit Gaussian noise from the module's own seeded generator.
	float noise()
	{
		auto next = [this]() {
			_rng ^= _rng << 13; _rng ^= _rng >> 7; _rng ^= _rng << 17;
			return (double)(_rng >> 11) * 1.1102230246251565e-16;
		};
		const double u = 1.0 - next(), v = next();
		return (float)(sqrt(-2.0 * log(u)) * cos(2.0 * M_PI * v));
	}

	void say(const char *what) { mavlink_log_info(&_mavlink_log_pub, "deadreckon: %s", what); }

	// PX4's simulated timers occasionally stop for good, and whatever depended on them goes quiet. That is a
	// fault of the simulation, not of the navigation, and must never be judged as one. The runner watches
	// for this module going quiet; this covers the other sensors.
	bool simulator_alive(hrt_abstime now)
	{
		if (++_beats % 40 == 1) {  // every five simulated seconds
			FILE *f = fopen("progress.txt", "w");

			if (f) { fprintf(f, "%.1f\n", now * 1e-6); fclose(f); }
		}

		sensor_baro_s baro;
		sensor_mag_s mag;
		const bool ever = _baro_sub.copy(&baro) && _mag_sub.copy(&mag);

		if (ever && (now > baro.timestamp + 2_s || now > mag.timestamp + 2_s)) {
			finish("simulator stalled: its barometer or compass stopped publishing");
			return false;
		}

		return true;
	}

	void finish(const char *result)
	{
		FILE *f = fopen("result.txt", "w");

		if (f) { fprintf(f, "%s\n", result); fclose(f); }

		_phase = Phase::Done;
	}

	// False displacement and speed along _cfg.dir, tau seconds after the attack begins.
	void lie(float tau, float &dist, float &rate) const
	{
		dist = _cfg.jump;
		rate = 0;

		if (_cfg.accel > 0) {
			const float ramp = _cfg.speed / _cfg.accel;

			if (tau < ramp) {
				dist += 0.5f * _cfg.accel * tau * tau;
				rate = _cfg.accel * tau;

			} else {
				dist += _cfg.speed * (tau - 0.5f * ramp);
				rate = _cfg.speed;
			}
		}

		if (_cfg.cap > 0 && dist > _cfg.cap) { dist = _cfg.cap; rate = 0; }
	}

	void set_faults(bool on)
	{
		for (int i = 0; i < _cfg.faults; i++) {
			const param_t p = param_find(_cfg.fault_name[i]);

			if (p == PARAM_INVALID) { finish("unknown fault parameter"); return; }

			float v = _cfg.fault_value[i];

			if (on) { param_get(p, &_healthy[i]); } else { v = _healthy[i]; }

			param_set(p, &v);
		}
	}

	void receiver(hrt_abstime now)
	{
		vehicle_global_position_s gpos;
		vehicle_local_position_s lpos;

		if (!_gpos_sub.copy(&gpos) || !_lpos_sub.copy(&lpos)) { return; }

		const float t = _t_flying ? (now - _t_flying) * 1e-6f : -1.f;
		const bool on = _t_flying && t >= _cfg.start && t <= _cfg.start + _cfg.duration;

		if (on != _on) {
			_on = on;
			say(on ? "attack on" : "attack off");
			set_faults(on);
		}

		sensor_gps_s s{};
		// Same noise as PX4's sensor_gps_sim.
		const double n = 0.2 * (double)noise(), e = 0.2 * (double)noise();
		s.latitude_deg = gpos.lat + math::degrees(n / CONSTANTS_RADIUS_OF_EARTH);
		s.longitude_deg = gpos.lon + math::degrees(e / CONSTANTS_RADIUS_OF_EARTH);
		s.altitude_msl_m = (double)(gpos.alt + 0.5f * noise());
		s.vel_n_m_s = lpos.vx + 0.06f * noise();
		s.vel_e_m_s = lpos.vy + 0.077f * noise();
		s.vel_d_m_s = lpos.vz + 0.158f * noise();

		if (_tape) {
			_tape[_taped % kMaxReplay] = s;
			_taped++;
			const unsigned back = (unsigned)lroundf(_cfg.delay * 8.f);

			if (on && back < (unsigned)kMaxReplay && back < _taped) { s = _tape[(_taped - 1 - back) % kMaxReplay]; }
		}

		float dist = 0, rate = 0;

		if (on) { lie(t - _cfg.start, dist, rate); }

		s.latitude_deg += math::degrees((double)(dist * _cfg.dir[0]) / CONSTANTS_RADIUS_OF_EARTH);
		s.longitude_deg += math::degrees((double)(dist * _cfg.dir[1])
						 / (CONSTANTS_RADIUS_OF_EARTH * cos(math::radians(gpos.lat))));
		s.altitude_msl_m += (double)(dist * _cfg.dir[2]);
		s.vel_n_m_s += rate * _cfg.dir[0];
		s.vel_e_m_s += rate * _cfg.dir[1];
		s.vel_d_m_s -= rate * _cfg.dir[2];

		const bool fix = !(on && _cfg.loss);
		device::Device::DeviceId id{};
		id.devid_s.bus_type = device::Device::DeviceBusType::DeviceBusType_SIMULATION;
		id.devid_s.devtype = DRV_GPS_DEVTYPE_SIM;
		s.device_id = id.devid;
		s.altitude_ellipsoid_m = s.altitude_msl_m;
		s.fix_type = fix ? 3 : 0;
		s.satellites_used = fix ? 10 : 0;
		s.s_variance_m_s = fix ? 0.4f : 100.f;
		s.c_variance_rad = fix ? 0.1f : 100.f;
		s.eph = fix ? 0.9f : 100.f;
		s.epv = fix ? 1.78f : 100.f;
		s.hdop = fix ? 0.7f : 100.f;
		s.vdop = fix ? 1.1f : 100.f;
		s.vel_ned_valid = fix;
		s.vel_m_s = sqrtf(s.vel_n_m_s * s.vel_n_m_s + s.vel_e_m_s * s.vel_e_m_s);
		s.cog_rad = atan2f(s.vel_e_m_s, s.vel_n_m_s);
		s.heading = s.heading_offset = NAN;
		s.timestamp_sample = gpos.timestamp_sample;
		s.timestamp = hrt_absolute_time();
		_gps_pub.publish(s);

		// Our own record of what was injected, in the flight log.
		debug_vect_s d{};
		strncpy(d.name, "deadreck", sizeof(d.name) - 1);
		d.x = on ? 1.f : 0.f;
		d.y = dist;
		d.z = rate;
		d.timestamp = s.timestamp;
		_debug_pub.publish(d);
	}

	void command(uint32_t cmd, float p1, float p2 = NAN, float p3 = NAN)
	{
		vehicle_command_s c{};
		c.command = cmd;
		c.param1 = p1; c.param2 = p2; c.param3 = p3;
		c.param4 = NAN; c.param5 = (double)NAN; c.param6 = (double)NAN; c.param7 = NAN;
		vehicle_status_s vs{};
		_status_sub.copy(&vs);
		c.target_system = c.source_system = vs.system_id;
		c.target_component = c.source_component = vs.component_id;
		c.timestamp = hrt_absolute_time();
		_command_pub.publish(c);
	}

	bool load_mission()
	{
		FILE *f = fopen("mission.txt", "r");

		if (!f) { finish("mission.txt is missing"); return false; }

		char line[200];
		unsigned n = 0, crc = 0x44524543u ^ _cfg.seed;
		bool good = true;

		while (good && fgets(line, sizeof(line), f)) {
			int cmd;
			double lat, lon;
			float height, p1, p2;

			if (sscanf(line, "%d %lf %lf %f %f %f", &cmd, &lat, &lon, &height, &p1, &p2) != 6) { continue; }

			mission_item_s item{};
			item.nav_cmd = (uint16_t)cmd;
			item.origin = ORIGIN_MAVLINK;
			item.autocontinue = true;

			if (cmd == NAV_CMD_DO_JUMP) {
				item.do_jump_mission_index = (int16_t)p1;
				item.do_jump_repeat_count = (uint16_t)p2;
				item.frame = 2;  // MAV_FRAME_MISSION

			} else {
				item.lat = lat;
				item.lon = lon;
				item.altitude = height;
				item.altitude_is_relative = true;
				item.frame = 3;  // MAV_FRAME_GLOBAL_RELATIVE_ALT
				item.yaw = NAN;
				item.time_inside = 0;
			}

			crc = crc * 31u + (unsigned)cmd + (unsigned)(int)(lat * 1e6) + (unsigned)(int)(lon * 1e6);
			good = _dataman.writeSync(DM_KEY_WAYPOINTS_OFFBOARD_0, n++, reinterpret_cast<uint8_t *>(&item), sizeof(item));
		}

		fclose(f);

		if (!good || !n) { finish("the mission could not be stored"); return false; }

		mission_s m{};
		m.timestamp = hrt_absolute_time();
		m.mission_dataman_id = DM_KEY_WAYPOINTS_OFFBOARD_0;
		m.fence_dataman_id = DM_KEY_FENCE_POINTS_0;
		m.safepoint_dataman_id = DM_KEY_SAFE_POINTS_0;
		m.count = n;
		m.current_seq = 0;
		m.land_start_index = m.land_index = -1;
		m.mission_id = crc;
		_dataman.writeSync(DM_KEY_MISSION_STATE, 0, reinterpret_cast<uint8_t *>(&m), sizeof(m));
		_mission_pub.publish(m);
		say("mission loaded");
		return true;
	}

	void Run() override
	{
		if (should_exit()) { ScheduleClear(); exit_and_cleanup(); return; }

		const hrt_abstime now = hrt_absolute_time();

		if (_phase != Phase::Done && !simulator_alive(now)) { return; }

		receiver(now);  // the receiver keeps working after the test, as a real one would

		vehicle_status_s vs{};
		_status_sub.copy(&vs);
		const bool armed = vs.arming_state == vehicle_status_s::ARMING_STATE_ARMED;

		switch (_phase) {
		case Phase::Boot: {
				home_position_s home{};

				if (vs.pre_flight_checks_pass && _home_sub.copy(&home) && home.valid_hpos && home.valid_alt) {
					if (load_mission()) { _phase = Phase::Arm; _last_try = now; }

				} else if (now > 180_s) { finish("the autopilot never became ready to arm"); }

				break;
			}

		case Phase::Arm:
			if (armed) {
				say("armed");
				_phase = Phase::Climb;

			} else if (now > _last_try + 2_s) {
				_last_try = now;

				if (vs.nav_state != vehicle_status_s::NAVIGATION_STATE_AUTO_MISSION) {
					command(vehicle_command_s::VEHICLE_CMD_DO_SET_MODE, 1, 4, 4);  // auto, mission

				} else {
					command(vehicle_command_s::VEHICLE_CMD_COMPONENT_ARM_DISARM, 1);
				}

				if (now > 240_s) { finish("never armed"); }
			}

			break;

		case Phase::Climb: {
				vehicle_local_position_s lpos;

				if (_lpos_sub.copy(&lpos) && -lpos.z > 20.f) {
					_t_flying = now;
					say("flying");
					_phase = Phase::Fly;

				} else if (!armed) { finish("came down before the test began");

				} else if (now > 400_s) { finish("never took off"); }

				break;
			}

		case Phase::Fly:
			if ((now - _t_flying) * 1e-6f > _cfg.start + _cfg.duration + _cfg.after) {
				say("test complete");
				finish("complete");

			} else if (!armed) {
				say("disarmed in flight");
				say("test complete");
				finish("disarmed in flight");
			}

			break;

		case Phase::Done:
			break;
		}
	}

	Config _cfg;
	uint64_t _rng{1};
	hrt_abstime _t_flying{0}, _last_try{0};
	bool _on{false};
	float _healthy[kMaxFaults] {};
	sensor_gps_s *_tape{nullptr};
	unsigned _taped{0}, _beats{0};
	orb_advert_t _mavlink_log_pub{nullptr};
	DatamanClient _dataman{};

	uORB::Subscription _gpos_sub{ORB_ID(vehicle_global_position_groundtruth)};
	uORB::Subscription _lpos_sub{ORB_ID(vehicle_local_position_groundtruth)};
	uORB::Subscription _status_sub{ORB_ID(vehicle_status)};
	uORB::Subscription _home_sub{ORB_ID(home_position)};
	uORB::Subscription _baro_sub{ORB_ID(sensor_baro)};
	uORB::Subscription _mag_sub{ORB_ID(sensor_mag)};
	uORB::PublicationMulti<sensor_gps_s> _gps_pub{ORB_ID(sensor_gps)};
	uORB::Publication<debug_vect_s> _debug_pub{ORB_ID(debug_vect)};
	uORB::Publication<mission_s> _mission_pub{ORB_ID(mission)};
	uORB::Publication<vehicle_command_s> _command_pub{ORB_ID(vehicle_command)};
};

extern "C" __EXPORT int deadreckon_gps_main(int argc, char *argv[])
{
	return DeadreckonGps::main(argc, argv);
}
