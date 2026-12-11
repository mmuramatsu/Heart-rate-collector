import asyncio
import datetime
import time as ts

from bleak import BleakClient
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from PyQt5.QtCore import QThread, pyqtSignal


from lib.Data import Data
from lib.Data_ecg import Data_ecg
from lib.Data_rr import Data_rr
from lib.heart_signal_processor import clean_rr_intervals


# UUID for model number
MODEL_NBR_UUID = '00002a24-0000-1000-8000-00805f9b34fb'
# UUID for manufacturer name
MANUFACTURER_NAME_UUID = '00002a29-0000-1000-8000-00805f9b34fb'
# UUID for battery level
BATTERY_LEVEL_UUID = '00002a19-0000-1000-8000-00805f9b34fb'
# UUID for Heart Rate Measurement
HEART_RATE = '00002a37-0000-1000-8000-00805f9b34fb'
# UUID for connection establishment with device
PMD_SERVICE = 'FB005C80-02E7-1CAD-8ACD2D8DF0C8'
# UUID for request stream settings
PMD_CONTROL = 'FB005C81-02E7-F387-1CAD-8ACD2D8DF0C8'
# UUID for request start stream
PMD_DATA = 'FB005C82-02E7-F387-1CAD-8ACD2D8DF0C8'
# UUID for request ECG stream
ECG_WRITE = bytearray([0x02, 0x00, 0x00, 0x01, 0x82, 0x00, 0x01, 0x01, 0x0E, 0x00])


class Data_collector(QThread):
    '''
    Class responsible for performing data collection.
    '''

    # Variables that connect this thread with the main thread
    start_collecting = pyqtSignal()
    plot_signal = pyqtSignal(float, float, int)
    stop_signal = pyqtSignal()
    finished_signal = pyqtSignal()


    def __init__(self, address, display_graph, capture_ecg, save_current_time, output_filename, setting_values):
        '''
        Initialize the class variables

        Parameters:
            address (str): MAC address of the device;
            display_graph (boolean): flag that decides whether a graph with HR will be displayed or not;
            capture_ecg (boolean): flag that decides whether ECG will be captured with the RR;
            save_current_time (boolean): flag that decides if the current PC time will be saved;
            output_filename (string): filename of the ouput file;
            setting_values (dict): aditional settings for the experiment.
        '''

        super().__init__()
        self.address = address
        self.display_graph = display_graph
        self.capture_ecg = capture_ecg
        self.save_current_time = save_current_time
        self.output_filename = output_filename
        self.setting_values = setting_values


    def run(self):
        '''
        Function that are started when this WorkerThread are startd

        This function perform the data collection
        '''

        self.interrupt_flag = False

        # This object stores the ECG recorded
        self.data_ecg = Data_ecg()

        # This object stores the ECG recorded
        self.data_rr = Data_rr()

        # Run the events
        loop = asyncio.new_event_loop()

        loop.run_until_complete(self.connect())

        if self.data_ecg.time != []:
            # Saving the Raw data (time, timestamp, ecg)
            self.data_ecg.save_raw_data(self.output_filename + '-ecg', self.save_current_time)

        if self.data_rr.time != []:
            # Saving the Raw data (time, hr, rr)
            self.data_rr.save_raw_data(self.output_filename + '-rr', self.save_current_time, self.setting_values['representation_type_value'])

        self.save_config()

        # Send a signal to the main thread
        self.finished_signal.emit()


    def stop(self):
        '''
        This function stop the data collection
        '''

        # This method will be connected to the stop_signal
        self.interrupt_flag = True


    def parse_rr(self, sender, data):
        '''
        Parse the data receive from the device into numeric values and stores it in
        a Data object.

        Parameters:
            data (bytearray): Heart rate measurement received from the device
                Byte 0 - Flags:
                    Bit 0 - Heart rate value format: 0 -> UINT8 bpm, 1 -> UINT16 bpm
                    Bit 1..2 - Sensor contact status
                    Bit 3 - Energy expended status
                    Bit 4 - RR-interval: 0 -> No values are preent, 1 -> One or more
                    values are present
                    Bit 5, 6 and 7 - Unused
                Byte 1 - UINT8 BPM
                Byte 2..5 - UINT16 RR intervals
        '''

        # If the 4th bit of the bytearray is 1 then RR reads were sent
        if data[0] & 0b00010000 == 0b00010000:

            # Extract all RR intervals present in the BLE notification packet.
            # Each BLE Heart Rate Measurement packet may contain multiple UINT16
            # RR intervals (starting at byte 2), since more than one beat can
            # occur within the ~1 s notification window.
            # We compute the mean to preserve the 1:1 pipeline structure.
            offset = 2
            rr_intervals_in_packet = []
            while offset + 2 <= len(data):
                rr_raw = int.from_bytes(data[offset:offset + 2], byteorder='little', signed=False)
                # BLE RR intervals are in units of 1/1024 second.
                rr_intervals_in_packet.append(rr_raw * (1000.0 / 1024))
                offset += 2

            # Discard malformed packets that set the RR flag but contain no
            # valid RR data — their content is unreliable and a NaN value
            # would break downstream HRV metric calculations.
            if not rr_intervals_in_packet:
                return

            # data[1] is the HR read
            hr = data[1]

            # Initialize t0 on the very first packet
            if self.data_rr.time == []:
                self.data_rr.t0 = ts.time()

            base_t = ts.time() - self.data_rr.t0

            if self.save_current_time:
                base_cur_t = datetime.datetime.now()

            if self.setting_values.get('average_rr', False):
                # "Mean" mode: average all RR intervals into a single data point.
                t = base_t

                self.data_rr.time.append(t)
                self.data_rr.hr_values.append(hr)

                rr = np.mean(rr_intervals_in_packet)
                self.data_rr.rr_values.append(rr)

                if self.save_current_time:
                    cur_t = base_cur_t.time()
                    self.data_rr.current_time.append(cur_t)

                self._process_rr_data_point(t, hr, rr)

            else:
                # "All points" mode (default): each RR interval becomes its own
                # data point. The last beat in the packet is the most recent one,
                # so its timestamp is base_t. Earlier beats are estimated by
                # subtracting the sum of subsequent RR intervals from base_t.
                for i, rr in enumerate(rr_intervals_in_packet):
                    remaining_rr_sum = sum(rr_intervals_in_packet[i + 1:]) / 1000.0
                    t = base_t - remaining_rr_sum

                    self.data_rr.time.append(t)
                    self.data_rr.hr_values.append(hr)
                    self.data_rr.rr_values.append(rr)

                    if self.save_current_time:
                        cur_t = (base_cur_t - datetime.timedelta(seconds=remaining_rr_sum)).time()
                        self.data_rr.current_time.append(cur_t)

                    self._process_rr_data_point(t, hr, rr)

            # Console log
            if self.setting_values.get('average_rr', False):
                rr_mean = np.mean(rr_intervals_in_packet)
                ct_str = f'   Current_time: {base_cur_t.time()}' if self.save_current_time else ''
                print(f'Time: {base_t} s,{ct_str}   Heart rate: {hr} bpm,       RR-interval (mean of {len(rr_intervals_in_packet)}): {rr_mean:.1f} ms')
            else:
                for i, rr_val in enumerate(rr_intervals_in_packet):
                    remaining_rr_sum = sum(rr_intervals_in_packet[i + 1:]) / 1000.0
                    t_log = base_t - remaining_rr_sum
                    ct_str = ''
                    if self.save_current_time:
                        ct = (base_cur_t - datetime.timedelta(seconds=remaining_rr_sum)).time()
                        ct_str = f'   Current_time: {ct}'
                    print(f'Time: {t_log} s,{ct_str}   Heart rate: {hr} bpm,       RR-interval [{i+1}/{len(rr_intervals_in_packet)}]: {rr_val} ms')


    def _process_rr_data_point(self, t, hr, rr):
        '''
        Process a single RR data point: compute sdNN, advance the state machine,
        and emit the plot signal. Shared by both mean and expand modes.

        Parameters:
            t (float): elapsed time in seconds since t0
            hr (int): heart rate in BPM
            rr (float): RR interval value
        '''

        # Calculate the sdNN if necessary
        if self.setting_values['representation_type'] == 1:
            rr_window = int(self.setting_values['rr_window'])

            nn_intervals = clean_rr_intervals(self.data_rr.rr_values, verbose=False)

            if len(nn_intervals) < rr_window:
                std = np.std(nn_intervals)
            else:
                std = np.std(nn_intervals[-rr_window:])

            self.data_rr.std.append(std)

        # Calculate the state based on time, if necessary
        if self.setting_values['display_states']:
            target_state = 0 if self.data_rr.current_state == 0 else 1
            max_time = int(self.setting_values[f'time_in_state_{target_state}'])
            self.data_rr.state.append(target_state if self.data_rr.count_state < max_time else 1 - target_state)

            self.data_rr.count_state += 1

            if self.data_rr.count_state >= max_time:
                self.data_rr.count_state = 0

                self.data_rr.current_state = 1 if target_state == 0 else 0

        if self.display_graph:
            # Plot the HR values list
            if self.setting_values['representation_type'] == 0:
                self.plot_signal.emit(t if not self.save_current_time else len(self.data_rr.time)-1, hr, self.data_rr.state[-1])
            elif self.setting_values['representation_type'] == 1:
                self.plot_signal.emit(t if not self.save_current_time else len(self.data_rr.time)-1, std, self.data_rr.state[-1])


    def parse_ecg(self, sender, data):
        '''
        Parse the data receive from the device into numeric values and stores it in
        a Data object.

        Parameters:
            data (bytearray): ECG measurement received from the device
        '''

        if data[0] == 0x00:
            cur_pc_time = ts.time()

            if self.save_current_time:
                cur_t = datetime.datetime.now()
                
            if self.data_ecg.time == []:
                # Sets t0 to current time
                self.data_ecg.t0 = cur_pc_time
                t = 0.0
            else:
                t = cur_pc_time - self.data_ecg.t0

            base_timestamp_ns = self.convert_to_unsigned_long(data, 1, 8)
            step = 3
            samples = data[10:]
            offset = 0
            sample_index = 0

            # Sampling rate of Polar H10 is 130 Hz
            sampling_interval_ns = 1_000_000_000 / 130.0
            sampling_interval_s = 1.0 / 130.0
            sampling_interval_delta = datetime.timedelta(seconds=sampling_interval_s)

            while offset < len(samples):
                ecg = self.convert_array_to_signed_int(samples, offset, step)
                offset += step

                self.data_ecg.time.append(t + (sample_index * sampling_interval_s))
                self.data_ecg.timestamp.append(base_timestamp_ns + (sample_index * sampling_interval_ns))
                self.data_ecg.ecg.append(ecg)

                if self.save_current_time:
                    incremented_cur_t = cur_t + (sample_index * sampling_interval_delta)
                    self.data_ecg.current_time.append(incremented_cur_t.time())


    def convert_array_to_signed_int(self, data, offset, length):
        '''
        This function convert a bytearray in a signed int
        '''

        return int.from_bytes(
            bytearray(data[offset : offset + length]), byteorder='little', signed=True,
        )


    def convert_to_unsigned_long(self, data, offset, length):
        '''
        This function convert to a unsigned long
        '''

        return int.from_bytes(
            bytearray(data[offset : offset + length]), byteorder='little', signed=False,
        )


    async def check_connection(self, client):
        '''
        Check if the connection to the device has been established

        Parameters:
            client (BleakClient): Client connected to the device
        '''

        if client.is_connected:
            print("------ Device is connected ------")

            # Retrieve device characteristics

            model_number = await client.read_gatt_char(MODEL_NBR_UUID)
            print("Model Number: {0}".format("".join(map(chr, model_number))))

            manufacturer_name = await client.read_gatt_char(MANUFACTURER_NAME_UUID)
            print("Manufacturer Name: {0}".format("".join(map(chr, manufacturer_name))))

            battery_level = await client.read_gatt_char(BATTERY_LEVEL_UUID)
            print("Battery Level: {0}%".format(int(battery_level[0])))

        else:
            print('Error: Unable to connect to the device')


    async def process(self, client):
        '''
        This function will record the data receive from the device

        Parameters:
            client (BleakClient): Client connected to the device
        '''

        if client.is_connected:

            if self.capture_ecg:
                att_read = await client.read_gatt_char(PMD_CONTROL)

                await client.write_gatt_char(PMD_CONTROL, ECG_WRITE)

                # Start receiving ecg data
                await client.start_notify(PMD_DATA, self.parse_ecg)

            # Start receiving data
            await client.start_notify(HEART_RATE, self.parse_rr)

            self.start_collecting.emit()

            while not self.interrupt_flag:
                await asyncio.sleep(1)

            # Stop receiving data
            await client.stop_notify(HEART_RATE)

            if self.capture_ecg:
                await client.stop_notify(PMD_DATA)
        else:
            print('Error: Unable to connect to the device')


    async def connect(self):
        '''
        Connected to the device
        '''

        print('------ Connecting to the Polar H10 ------\n\n')

        try:
            async with BleakClient(self.address) as client:

                # Check the connected
                task = asyncio.create_task(self.check_connection(client))

                await asyncio.gather(task)

                print('------ Start to recording data ------')

                # Record the data
                task = asyncio.create_task(self.process(client))

                await asyncio.gather(task)
                print('------ Recording stopped  ------\n\n')

                await client.disconnect()

        except Exception as e:
            print(e)
    

    def save_config(self):
        '''
        '''
        df = pd.DataFrame([self.setting_values])

        filename = 'config-' + str(datetime.datetime.now()) + '.csv'

        df.to_csv(filename, sep=',', header=True)

        print (f'------ Save config in \"{filename}\" ------\n\n')