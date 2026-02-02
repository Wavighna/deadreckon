# PX4 configures external modules before its own targets exist, so none can be named as a dependency.
px4_add_module(
	MODULE modules__deadreckon_gps
	MAIN deadreckon_gps
	STACK_MAIN 4096
	SRCS
		DeadreckonGps.cpp
	)
