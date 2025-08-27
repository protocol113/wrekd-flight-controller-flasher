# DSHOT Command Documentation

This document provides an overview of the `dshot_command.py` script, which defines the structure for DSHOT commands used in Betaflight.

## `dshot_command.py`

This module contains enumerations and a class that define the DSHOT commands for controlling ESCs (Electronic Speed Controllers).

### `DshotCommands(Enum)`

This enumeration lists all the available DSHOT commands. Each command has a unique integer value that represents the command to be sent to the ESC.

**Examples of commands:**

-   `DSHOT_CMD_MOTOR_STOP`: Stops the motor.
-   `DSHOT_CMD_BEACON1` through `DSHOT_CMD_BEACON5`: Activates different beacon sounds.
-   `DSHOT_CMD_SAVE_SETTINGS`: Saves the ESC settings.
-   `DSHOT_CMD_SPIN_DIRECTION_NORMAL` and `DSHOT_CMD_SPIN_DIRECTION_REVERSED`: Sets the motor spin direction.

### `DshotCommandType(Enum)`

This enumeration defines the two ways a DSHOT command can be sent:

-   `DSHOT_CMD_TYPE_INLINE`: The command is sent as part of the regular motor signal, which requires the motors to be enabled.
-   `DSHOT_CMD_TYPE_BLOCKING`: The command is sent in a blocking manner, which requires the motors to be disabled.

### `DshotCommand` Class

This class serves as a container for the DSHOT command enumerations and also includes the `ALL_MOTORS` constant (with a value of 255), which is used to indicate that a command should be applied to all connected motors.
