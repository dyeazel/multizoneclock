import digitalio
import time

STATE_RESET = -1
STATE_NONE = 0
STATE_DOWN = 1
STATE_SHORT_PRESS = 2
STATE_LONG_PRESS = 3

LONG_PRESS_S = 1.5
DEBOUNCE_S = 0.2

__button_states = dict()

class Input():
    def __init__(self, id, pin, short_value, long_value):
        self.id = id
        self.last_press_time = 0
        self.short_value = short_value
        self.long_value = long_value
        self.key_pressed_previous = False
        self.state = STATE_NONE
        self.pin = pin
        # Set up the pin
        if pin != 0:
            self.key_pin = digitalio.DigitalInOut(pin)
            self.key_pin.direction = digitalio.Direction.INPUT
            self.key_pin.pull = digitalio.Pull.UP


    def __keydown(self):
        if not self.key_pressed_previous:
            # Not pressed the last time we checked.
            self.key_pressed_previous = True
            # Capture the time when it was pressed.
            self.last_press_time = time.monotonic()

            # Make sure this is down the first time through.
            self.state = STATE_DOWN

            print("keydown {}".format(self.id))
            
            # Green LED for short press.
            led[0] = (0, 255, 0)
        elif (time.monotonic() - self.last_press_time) >= LONG_PRESS_S:
            # Previously pressed, currently pressed and passed the threshold for long press. 

            if self.state != STATE_RESET:
                # If the state is reset then the long press was already read.
                self.state = STATE_LONG_PRESS      

            # Change to blue.
            if led[0][0] == 0:
                led[0] = (0, 0, 255)

            # Capture the time when it was pressed.
            self.last_press_time = time.monotonic()
        
    
    def __key_not_pressed(self):
        if self.key_pressed_previous:
            # Key was previously pressed
            
            # state should be none or reset.

            # If we didn't already do a long press then this is a short press.
            if (self.state == STATE_DOWN) and (self.state != STATE_LONG_PRESS):
                self.state = STATE_SHORT_PRESS

            # Turn the LED off
            led[0] = LED_OFF

            self.key_pressed_previous = False
            # NOTE: Leave last_press_time as-is for debounce.
        
        if self.state == STATE_RESET:
            # Clear when we're done.
            self.state = STATE_NONE


    def check_state(self):
        if (self.pin != 0) and ((time.monotonic() - self.last_press_time) > DEBOUNCE_S):
            # Make sure the minimum amount of time has passed, for debouncing.

            # The button is pressed if the pin is grounded.
            key_pressed = not self.key_pin.value

            if key_pressed:
                self.__keydown()
            else:
                # Key is up (pin is not grounded).
                self.__key_not_pressed()


    # Gets the current state and sets the state to none.
    def get_state_and_reset(self):
        result = self.state
        # We've consumed the state, so reset it.
        self.state = STATE_RESET

        return result


def __chord_value(button_states):
    result = STATE_NONE

    for key in button_states:
        inp = button_states[key]
        state = inp.get_state_and_reset()
        
        print("button {} {}".format(key, state))

        if state > STATE_DOWN:
            # Short or long state for current button.
            
            # Get the most significant state.
            result = max(result, state)

    return result


# Sends the key/strings defined if state is short or long.
# Returns true if a value was emitted.
def __emit_key(inputs, key, state):
    result = False

    if (key != '') and (state != STATE_NONE):        
        if key in inputs:
            if state == STATE_SHORT_PRESS:
                value = inputs[key].short_value
            else:
                value = inputs[key].long_value
            
            print("{}: {} press for -> {}".format(key, state, value))

            result = __emit_value(value)            
        else:
            print("invalid key {}".format(key))
            led[0] = (50, 0, 0)
            time.sleep(0.5)
            # Need to set this to True so that the caller clears any button states.
            result = True

    return result


def __emit_value(value):
    result = False

    if value != '':
        # Non-empty value, so we have a value to output.
        result = True

        if OUTPUT_HID:
            if isinstance(value, str):  # If it's a string...
                keyboard_layout.write(value)  # ...Print the string
            else:  # If it's not a string...
                keyboard.press(value)  # "Press"...
                keyboard.release_all()  # ..."Release"!
    
    return result


def clear_button_states():
    global __button_states

    for key in __button_states:
        inp = __button_states[key]
        inp.get_state_and_reset()

    __button_states.clear()


def check_pressed_buttons(inputs):
    global __button_states
    global key_active

    # Capture any button that is currently, but not previously pressed.
    # button_states should contain any buttons pressed previously.
    for key in inputs:
        inp = inputs[key]
        if (inp.state > STATE_NONE) and (key not in __button_states.keys()):
            # Button has short or long press and isn't already in our dictionary.
            __button_states[key] = inp

    if len(__button_states) > 2:
        # We only support up to two buttons at a time.
        print("{} buttons pressed. Maximum of 2 is supported".format(len(__button_states)))
        clear_button_states()

    # At least one key is active if we have any button.
    key_active = len(__button_states) > 0

    # Get the most significant event from any button
    state = STATE_NONE
    for key in __button_states:
        state = max(state, inputs[key].state)

    if (state > STATE_DOWN):
        # One or more buttons in short or long state.
        
        if len(__button_states) == 1:
            # Get the key for this button.
            key = list(__button_states.keys())[0]
            # For a single button that's pressed, we simply need to get the state (if any) and reset.
            state = __button_states[key].get_state_and_reset()
        elif len(__button_states) == 2:
            key = ''
            # Get a sorted list of keys and build a string with them.
            # This should correspond to a key of inputs.
            for k in sorted(__button_states.keys()):
                key += k

            state = __chord_value(__button_states)
        else:
            key = ''
            state = STATE_NONE
            clear_button_states()

        print("{} ({}, {})".format(len(__button_states), key, state))

        if __emit_key(inputs, key, state):
            # If emitted a value then we're done with the current buttons and can clear the dictionary.
            clear_button_states()


def check_buttons(inputs):
    for key in inputs:
        inputs[key].check_state()
    
    check_pressed_buttons(inputs)