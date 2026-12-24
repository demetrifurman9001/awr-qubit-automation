import json

import numpy as np
import pandas as pd

from AWR_analysis import AWR_analysis as BaseAWRAnalysis


class AWR_analysis_windowed(BaseAWRAnalysis):
    

    DEFAULT_FREQ_RANGES = {
        "qubit": (1.0, 4.0),
        "bus": (4.0, 6.0),
        "readout": (6.0, 8.0),
        "rr": (6.0, 8.0),
    }
    DEFAULT_SEARCH_HALF_WIDTH = 1.0

    @staticmethod
    def _data_looks_like_hz(freq_values):
        freq_values = np.asarray(freq_values)
        finite_freqs = freq_values[np.isfinite(freq_values)]
        return bool(finite_freqs.size and np.nanmax(np.abs(finite_freqs)) > 1e6)

    @staticmethod
    def _frequency_value_for_data(freq_values, value):
        if value is None:
            return None

        value = float(value)
        data_is_hz = AWR_analysis_windowed._data_looks_like_hz(freq_values)
        if data_is_hz and abs(value) < 1e6:
            return value * 1e9
        if not data_is_hz and abs(value) > 1e6:
            return value / 1e9
        return value

    @staticmethod
    def _target_frequency_range(freq_values, target_freq, search_half_width=None):
        if target_freq is None:
            return None

        if search_half_width is None:
            search_half_width = AWR_analysis_windowed.DEFAULT_SEARCH_HALF_WIDTH

        if isinstance(target_freq, dict):
            targets = list(target_freq.values())
        elif isinstance(target_freq, (list, tuple, np.ndarray)):
            targets = list(target_freq)
        else:
            targets = [target_freq]

        targets = [
            AWR_analysis_windowed._frequency_value_for_data(freq_values, target)
            for target in targets
            if target is not None
        ]
        if not targets:
            return None

        search_half_width = AWR_analysis_windowed._frequency_value_for_data(
            freq_values, search_half_width
        )
        return min(targets) - search_half_width, max(targets) + search_half_width

    @staticmethod
    def _resolve_freq_range(
        freq_values, freq_range=None, target_freq=None, search_half_width=None
    ):
        if freq_range is None and target_freq is not None:
            freq_range = AWR_analysis_windowed._target_frequency_range(
                freq_values, target_freq, search_half_width
            )
        return AWR_analysis_windowed._normalize_freq_range(freq_values, freq_range)

    @staticmethod
    def _select_mode_by_target(modes, target_freq=None, freq_values=None):
        modes = np.asarray(modes, dtype=float)
        if modes.size == 0 or target_freq is None:
            return modes

        if freq_values is None:
            target = float(target_freq)
        else:
            target = AWR_analysis_windowed._frequency_value_for_data(
                freq_values, target_freq
            )
        index = int(np.nanargmin(np.abs(modes - target)))
        return np.array([modes[index]])

    @staticmethod
    def _normalize_freq_range(freq_values, freq_range=None):
        if freq_range is None:
            return None

        if isinstance(freq_range, str):
            key = freq_range.lower()
            if key not in AWR_analysis_windowed.DEFAULT_FREQ_RANGES:
                raise ValueError(
                    f"Unknown freq_range '{freq_range}'. Use one of "
                    f"{list(AWR_analysis_windowed.DEFAULT_FREQ_RANGES)} or a (min, max) tuple."
                )
            freq_range = AWR_analysis_windowed.DEFAULT_FREQ_RANGES[key]

        if len(freq_range) != 2:
            raise ValueError("freq_range must be (min_freq, max_freq).")

        f_min, f_max = freq_range
        if f_min is not None and f_max is not None and f_min > f_max:
            raise ValueError("freq_range minimum cannot be larger than maximum.")

        freq_values = np.asarray(freq_values)
        finite_freqs = freq_values[np.isfinite(freq_values)]
        if finite_freqs.size and np.nanmax(np.abs(finite_freqs)) > 1e6:
            if f_min is not None and abs(f_min) < 1e6:
                f_min *= 1e9
            if f_max is not None and abs(f_max) < 1e6:
                f_max *= 1e9

        return f_min, f_max

    @staticmethod
    def filter_frequency_range(
        Y_df, freq_range=None, target_freq=None, search_half_width=None
    ):
        if freq_range is None:
            if target_freq is None:
                return Y_df
        if "Freq" not in Y_df.columns:
            raise KeyError("Dataframe must contain a 'Freq' column.")

        f_min, f_max = AWR_analysis_windowed._resolve_freq_range(
            Y_df["Freq"], freq_range, target_freq, search_half_width
        )
        if f_min is None and f_max is None:
            return Y_df

        mask = pd.Series(True, index=Y_df.index)
        if f_min is not None:
            mask = mask & (Y_df["Freq"] >= f_min)
        if f_max is not None:
            mask = mask & (Y_df["Freq"] <= f_max)

        filtered_df = Y_df.loc[mask].reset_index(drop=True)
        if filtered_df.empty:
            raise ValueError("No admittance data points were found inside freq_range.")
        return filtered_df

    @staticmethod
    def filter_frequency_arrays(
        freq, *arrays, freq_range=None, target_freq=None, search_half_width=None
    ):
        freq = np.asarray(freq)
        arrays = [np.asarray(array) for array in arrays]
        if freq_range is None and target_freq is None:
            return (freq, *arrays)

        f_min, f_max = AWR_analysis_windowed._resolve_freq_range(
            freq, freq_range, target_freq, search_half_width
        )
        mask = np.ones(freq.shape, dtype=bool)
        if f_min is not None:
            mask = mask & (freq >= f_min)
        if f_max is not None:
            mask = mask & (freq <= f_max)
        if not np.any(mask):
            raise ValueError("No frequency points were found inside freq_range.")

        return (freq[mask], *(array[mask] for array in arrays))

    ###
    # We take a touchstone file from AWR with real/imaginary impedance values across a port
    # Now, we return a pandas dataframe that has a heading with real and imaginary values with frequency
    # Input: tfloc: - Desc: touchstone file location
    #                - Type: float
    #        freq_range: - Desc: optional frequency window to keep after reading the file
    #                    - Type: None, string key, or (min_freq, max_freq)
    # Output:        - Desc: Pandas dataframe with following heading:
    #                        Freq | ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N
    #                        Extra notes: frequency given in GHz and admittance values in 1/Ohms
    @staticmethod
    def read_Admittance_Datafile(
        tfloc, freq_range=None, target_freq=None, search_half_width=None
    ):
        df = BaseAWRAnalysis.read_Admittance_Datafile(tfloc)
        return AWR_analysis_windowed.filter_frequency_range(
            df,
            freq_range=freq_range,
            target_freq=target_freq,
            search_half_width=search_half_width,
        )

    @staticmethod
    def _as_integer_count(value, label):
        if isinstance(value, (int, np.integer)):
            count = int(value)
        elif isinstance(value, (float, np.floating)) and value.is_integer():
            count = int(value)
        else:
            raise ValueError(f"{label} must be an integer.")
        if count < 1:
            raise ValueError(f"{label} must be at least 1.")
        return np.int64(count)

    @staticmethod
    def _ynm_label(prefix, i, j):
        if i < 10 and j < 10:
            return f"{prefix}Y{i}{j}"
        return f"{prefix}Y{i}_{j}"

    @staticmethod
    def _nearest_index(freq, target_freq):
        return int(np.nanargmin(np.abs(np.asarray(freq) - target_freq)))

    @staticmethod
    def _frequency_to_hz(freq):
        freq = np.asarray(freq, dtype=float)
        finite_freqs = freq[np.isfinite(freq)]
        if finite_freqs.size and np.nanmax(np.abs(finite_freqs)) > 1e6:
            return freq
        return freq * 1e9

    @staticmethod
    def _angular_frequency(freq):
        return 2 * np.pi * AWR_analysis_windowed._frequency_to_hz(freq)

    ###
    # Find frequencies of modes from admittance data
    # Input: freq: - Desc: array of ordinary frequencies
    #              - Type: array
    #        Y_im: - Desc: Y_im data
    #              - Type: array
    #        freq_range: - Desc: optional frequency window. This is the windowed addition.
    #                    - Type: None, string key, or (min_freq, max_freq)
    # Output: - Desc: list of frequencies of modes (ordinary units)
    #         - Type: array
    @staticmethod
    def find_mode_freq_BBQ(
        freq,
        Y_im,
        freq_range=None,
        fallback="local_minimum",
        target_freq=None,
        search_half_width=None,
    ):
        freq, Y_im = AWR_analysis_windowed.filter_frequency_arrays(
            freq,
            Y_im,
            freq_range=freq_range,
            target_freq=target_freq,
            search_half_width=search_half_width,
        )

        freq = np.asarray(freq, dtype=float)
        Y_im = np.asarray(Y_im, dtype=float)
        modes = []

        for i in range(len(freq) - 1):
            y0 = Y_im[i]
            y1 = Y_im[i + 1]
            if y0 == 0:
                modes.append(freq[i])
            elif y0 * y1 < 0:
                # Linear interpolation is less grid-dependent than choosing i or i+1.
                modes.append(freq[i] - y0 * (freq[i + 1] - freq[i]) / (y1 - y0))

        if modes:
            return AWR_analysis_windowed._select_mode_by_target(
                np.array(modes), target_freq=target_freq, freq_values=freq
            )

        if fallback == "local_minimum":
            abs_y = np.abs(Y_im)
            local_min_indices = [
                i
                for i in range(1, len(abs_y) - 1)
                if abs_y[i] <= abs_y[i - 1] and abs_y[i] <= abs_y[i + 1]
            ]
            if local_min_indices:
                best_index = min(local_min_indices, key=lambda i: abs_y[i])
                return AWR_analysis_windowed._select_mode_by_target(
                    np.array([freq[best_index]]),
                    target_freq=target_freq,
                    freq_values=freq,
                )
            return np.array([])
        if fallback == "minimum":
            return AWR_analysis_windowed._select_mode_by_target(
                np.array([freq[np.nanargmin(np.abs(Y_im))]]),
                target_freq=target_freq,
                freq_values=freq,
            )
        if fallback is None:
            return np.array([])
        raise ValueError("fallback must be 'local_minimum', 'minimum', or None.")

    ###
    # Find frequencies of modes from admittance data. NOTE: when calling this function,
    # you will likely have to manually pick out the frequencies from the outputted array
    # Input: freq: - Desc: Df with header: "Freq"
    #              - Type: pandas df
    #        Y_im: - Desc: Y_im dataframe
    #              - Type: pandas df, note, needs to have same number of rows as freq
    # Output: - Desc: dataframe with mode indeces as one column and frequencies in the next
    #         - Type: pandas dataframe
    @staticmethod
    def find_mode_freq_BBQ_df(
        freq,
        Y_im,
        tol=1e-5,
        freq_range=None,
        fallback="local_minimum",
        target_freq=None,
        search_half_width=None,
    ):
        return AWR_analysis_windowed.find_mode_freq_BBQ(
            freq,
            Y_im,
            freq_range=freq_range,
            fallback=fallback,
            target_freq=target_freq,
            search_half_width=search_half_width,
        )

    ###
    # Takes a dataframe with admittance data of YNM (where N<=10) and returns the imaginary YNN terms
    # Input: Y_df: - Desc: A pandas dataframe with admittance data. Note, it should follow the format required by read_Admittance_Datafile:
    #                where the header is the following:    ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N
    #               - Type: pandas dataframe (header:String, data:float)
    # Output: - Desc: A pandas df with the following header: ImY11 | ImY22 |... |ImYN_N
    #         - Type: pandas dataframe (header:String, data:float)
    @staticmethod
    def give_Im_YNN(Y_df, nports=10):
        headers = [
            AWR_analysis_windowed._ynm_label("Im", i, i)
            for i in range(1, nports + 1)
        ]
        return Y_df[headers]

    ###
    # Takes a dataframe with admittance data of YNM (where N<=10) and returns the real YNN terms
    # Input: Y_df: - Desc: A pandas dataframe with admittance data. Note, it should follow the format required by read_Admittance_Datafile:
    #                where the header is the following:    ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N
    #               - Type: pandas dataframe (header:String, data:float)
    # Output: - Desc: A pandas df with the following header: ReY11 | ReY22 |... | ReYN_N
    #         - Type: pandas dataframe (header:String, data:float)
    @staticmethod
    def give_Re_YNN(Y_df, nports=10):
        headers = [
            AWR_analysis_windowed._ynm_label("Re", i, i)
            for i in range(1, nports + 1)
        ]
        return Y_df[headers]

    @staticmethod
    def _value_for_port(value, port, default=None):
        if value is None:
            return default
        if isinstance(value, dict):
            return value.get(port, value.get(str(port), default))
        if isinstance(value, (list, tuple, np.ndarray)):
            if len(value) == 0:
                return default
            index = port - 1
            if 0 <= index < len(value):
                return value[index]
            return default
        return value

    ###
    # Takes a dataframe with admittance data of the imaginary part of YNN (where N<=10) and returns the qubit capacitance
    # using a lumped element model (ie, the capacitance is the gradient of the imaginary admittance at the qubit ports with respect to angular frequency
    # and the value used is the value at the lowest frequency)
    # Input: Y_df: - Desc: A pandas dataframe with admittance data. Note, it should follow the format required by read_Admittance_Datafile:
    #                where the header is the following:    Freq | ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N
    #               - Type: pandas dataframe (header:String, data:float)
    #        freq_range: - Desc: optional frequency window. Defaults to the qubit window.
    #                    - Type: None, string key, or (min_freq, max_freq)
    # Output: - Desc: A pandas series with the following header: Freq | Qubit 1 | Qubit 2 | ... | Qubit N
    #         - Type: pandas series (header:String, data:float)
    @staticmethod
    def find_Lumped_Element_Qubit_Capacitance(
        Y_df,
        nqubits=10,
        freq_range="qubit",
        target_freq=None,
        search_half_width=None,
    ):
        # Windowed version: filter first so "lowest frequency" means the lowest frequency in the chosen qubit band.
        Y_df = AWR_analysis_windowed.filter_frequency_range(
            Y_df,
            freq_range=freq_range,
            target_freq=target_freq,
            search_half_width=search_half_width,
        )

        # Let's create a dataframe for the capcitances and a numpy array for frequencies
        number_of_ports = AWR_analysis_windowed._as_integer_count(nqubits, "nqubits")
        freqs = np.array(Y_df["Freq"])

        ## Now find the labels we want (ie, imaginary admittance from port to same port ground)
        ## and create the dataframe of imaginary admittances.
        headers = [
            AWR_analysis_windowed._ynm_label("Im", i, i)
            for i in range(1, number_of_ports + 1)
        ]

        # Now find the gradient of the data for the capacitance
        # Take care to note that we are taking the gradient with respect to
        # angular frequency and not just frequency
        cap_data = Y_df[headers].apply(
            lambda col: np.gradient(col, AWR_analysis_windowed._angular_frequency(freqs))
        )

        # Add a frequency column
        cap_df = pd.concat([pd.DataFrame({"Freq": freqs}), cap_data], axis=1)
        # Replace ImYNN with Qubit # label
        cap_df.columns = ["Freq"] + [f"Qubit {i}" for i in range(1, number_of_ports + 1)]
        # return the dataframe with the lowest frequency in the selected window
        return cap_df.iloc[0]

    ###
    # Takes a dataframe with admittance data of the imaginary part of YNN (where N<=10) and returns the resonators' frequencies
    # Input: Y_df: - Desc: A pandas dataframe with admittance data. Note, it should follow the format required by read_Admittance_Datafile:
    #                where the header is the following:    Freq | ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N
    #               - Type: pandas dataframe (header:String, data:float)
    #        freq_range: - Desc: optional frequency window. Defaults to the readout window.
    #                    - Type: None, string key, or (min_freq, max_freq)
    # Output: - Desc: A pandas series with the following header: Freq | Resonator 1 | Resonator 2 | ... | Resonator N
    #         - Type: pandas series (header:String, data:float)
    @staticmethod
    def find_Lumped_Element_Resonator_Freqency(
        Y_df,
        nqubits=10,
        freq_range="readout",
        fallback="local_minimum",
        target_freq=None,
        search_half_width=None,
    ):
        # Windowed version: filter first so zero crossings are searched only in the requested resonator band.
        Y_df = AWR_analysis_windowed.filter_frequency_range(
            Y_df,
            freq_range=freq_range,
            target_freq=target_freq,
            search_half_width=search_half_width,
        )

        # Let's create a dataframe for the capcitances and a numpy array for frequencies
        number_of_ports = AWR_analysis_windowed._as_integer_count(nqubits, "nqubits")
        freqs = np.array(Y_df["Freq"])
        values = []

        # Search for the mode frequencies (ie, the zero crossing) of the resonator
        for i in range(1, number_of_ports + 1):
            col = AWR_analysis_windowed._ynm_label("Im", i, i)
            modes = AWR_analysis_windowed.find_mode_freq_BBQ(
                freqs,
                Y_df[col],
                fallback=fallback,
                target_freq=AWR_analysis_windowed._value_for_port(target_freq, i),
            )
            values.append(modes[0] if len(modes) else np.nan)

        # Create new header
        return pd.DataFrame([values], columns=[f"Resonator {i}" for i in range(1, number_of_ports + 1)])

    @staticmethod
    def find_Lumped_Element_Bus_Frequency(
        Y_df, nports=10, fallback="local_minimum", target_freq=None, search_half_width=None
    ):
        return AWR_analysis_windowed.find_Lumped_Element_Resonator_Freqency(
            Y_df,
            nqubits=nports,
            freq_range="bus",
            fallback=fallback,
            target_freq=target_freq,
            search_half_width=search_half_width,
        )

    @staticmethod
    def find_Lumped_Element_Readout_Frequency(
        Y_df, nports=10, fallback="local_minimum", target_freq=None, search_half_width=None
    ):
        return AWR_analysis_windowed.find_Lumped_Element_Resonator_Freqency(
            Y_df,
            nqubits=nports,
            freq_range="readout",
            fallback=fallback,
            target_freq=target_freq,
            search_half_width=search_half_width,
        )

    ###
    # Helper for a single resonator port. It uses the same lumped element model as
    # find_Lumped_Element_Resonator_Capacitance, but returns the mode frequency,
    # effective capacitance, effective inductance, and local Re(Y) at the chosen mode.
    @staticmethod
    def mode_parameters_from_port(
        Y_df,
        port=1,
        freq_range="readout",
        fallback="local_minimum",
        target_freq=None,
        search_half_width=None,
    ):
        Y_df = AWR_analysis_windowed.filter_frequency_range(
            Y_df,
            freq_range=freq_range,
            target_freq=target_freq,
            search_half_width=search_half_width,
        )
        freqs = np.array(Y_df["Freq"])
        im_col = AWR_analysis_windowed._ynm_label("Im", port, port)
        re_col = AWR_analysis_windowed._ynm_label("Re", port, port)

        # Search for the mode frequency (ie, the zero crossing) of the resonator
        mode_freq = AWR_analysis_windowed.find_mode_freq_BBQ(
            freqs,
            Y_df[im_col],
            fallback=fallback,
            target_freq=target_freq,
        )
        if len(mode_freq) == 0:
            raise ValueError(
                f"No mode found on port {port} inside freq_range={freq_range!r}. "
                "Use fallback='minimum' if you intentionally want the closest boundary/global point."
            )
        mode_freq = mode_freq[0]
        index = AWR_analysis_windowed._nearest_index(freqs, mode_freq)

        # Now find the gradient of the data for the capacitance
        # Take care to note that we are taking the gradient with respect to
        # angular frequency and not just frequency
        dY_im = np.gradient(Y_df[im_col], AWR_analysis_windowed._angular_frequency(freqs))
        mode_freq_hz = AWR_analysis_windowed._frequency_to_hz([mode_freq])[0]

        # Divide by 2 to get the resonator capacitance.
        C = dY_im[index] / 2
        L = 2 / ((2 * np.pi * mode_freq_hz) ** 2 * dY_im[index])

        return {
            "mode_frequency": mode_freq,
            "frequency": mode_freq,
            "index": index,
            "dImY_domega": dY_im[index],
            "ReY": Y_df[re_col].iloc[index],
            "C": C,
            "L": L,
        }

    ###
    # Takes a dataframe with admittance data of the imaginary part of YNN (where N<=10) and returns the resonator capacitance
    # using a lumped element model (ie, the capacitance is the gradient of the imaginary admittance at the resonator ports with respect to angular frequency
    # and the value used is the value at the lowest frequency divided by 2)
    # Input: Y_df: - Desc: A pandas dataframe with admittance data. Note, it should follow the format required by read_Admittance_Datafile:
    #                where the header is the following:    Freq | ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N
    #               - Type: pandas dataframe (header:String, data:float)
    #        freq_range: - Desc: optional frequency window. Defaults to the readout window.
    #                    - Type: None, string key, or (min_freq, max_freq)
    # Output: - Desc: A pandas series with the following header: Freq | Qubit 1 | Qubit 2 | ... | Qubit N
    #         - Type: pandas series (header:String, data:float)
    @staticmethod
    def find_Lumped_Element_Resonator_Capacitance(
        Y_df,
        nqubits=10,
        freq_range="readout",
        fallback="local_minimum",
        target_freq=None,
        search_half_width=None,
    ):
        ## Find the number of ports we are seeing, and raise a value error if the dataframe is
        ## not the correct shape
        number_of_ports = AWR_analysis_windowed._as_integer_count(nqubits, "nqubits")

        # Now, grab the index of the capacitance we want, assign the header,
        # and divide by 2 to get the resonator capacitance.
        caps = [
            AWR_analysis_windowed.mode_parameters_from_port(
                Y_df,
                port=i,
                freq_range=freq_range,
                fallback=fallback,
                target_freq=AWR_analysis_windowed._value_for_port(target_freq, i),
                search_half_width=search_half_width,
            )["C"]
            for i in range(1, number_of_ports + 1)
        ]
        return pd.DataFrame([caps], columns=[f"Readout Resonator {i}" for i in range(1, number_of_ports + 1)])

    ###
    # Helper for extracting a coupling capacitance between any two explicit ports.
    # This is useful for a small test structure where the two ports of interest are known.
    @staticmethod
    def find_coupling_capacitance_between_ports(
        Y_df,
        port_a,
        port_b,
        freq_range="qubit",
        absolute=True,
        target_freq=None,
        search_half_width=None,
    ):
        Y_df = AWR_analysis_windowed.filter_frequency_range(
            Y_df,
            freq_range=freq_range,
            target_freq=target_freq,
            search_half_width=search_half_width,
        )
        freqs = np.array(Y_df["Freq"])
        col = AWR_analysis_windowed._ynm_label("Im", port_a, port_b)

        # Now find the gradient of the data for the capacitance
        # Take care to note that we are taking the gradient with respect to
        # angular frequency and not just frequency
        cap = np.gradient(Y_df[col], AWR_analysis_windowed._angular_frequency(freqs))[0]
        return abs(cap) if absolute else cap

    ###
    # Takes a dataframe with admittance data of the imaginary part of YNM and returns the coupling capacitance
    # using a lumped element model (ie, the capacitance is the gradient of the imaginary admittance from the qubit to the
    # resonator port with respect to angular frequency and the value used is the value at the lowest frequency).
    # Input: Y_df: - Desc: A pandas dataframe with admittance data. Note, it should follow the format required by read_Admittance_Datafile:
    #                where the header is the following:    Freq | ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N
    #                Note that the first N-1 ports are the qubit ports and the last port is the resonator port
    #               - Type: pandas dataframe (header:String, data:float, Freq values in GHz, admittance in Ohms)
    #        freq_range: - Desc: optional frequency window. Defaults to the qubit window.
    #                    - Type: None, string key, or (min_freq, max_freq)
    # Output: - Desc: A pandas series with the following header: Freq | Qubit 1 | Qubit 2 | ... | Qubit N
    #         - Type: pandas series (header:String, data:float)
    @staticmethod
    def find_Lumped_Element_Coupling_Capacitance(
        Y_df, freq_range="qubit", target_freq=None, search_half_width=None
    ):
        # Windowed version: filter first so the extracted coupling is from the selected low-frequency band.
        Y_df = AWR_analysis_windowed.filter_frequency_range(
            Y_df,
            freq_range=freq_range,
            target_freq=target_freq,
            search_half_width=search_half_width,
        )

        # Let's create a dataframe for the capcitances and a numpy array for frequencies
        Y_data = Y_df.drop(columns=["Freq"])
        freqs = np.array(Y_df["Freq"])

        ## Find the number of ports we are seeing, and raise a value error if the dataframe is
        ## not the correct shape
        number_of_ports = np.sqrt(Y_data.shape[1] / 2)
        if not number_of_ports.is_integer():
            raise ValueError("capacitance dataframe is not the correct shape")
        number_of_ports = np.int64(number_of_ports)

        ## Now find the labels we want (ie, imaginary admittance from bus resonator port to each qubit port)
        ## and create the dataframe of imaginary admittances.
        headers = [
            AWR_analysis_windowed._ynm_label("Im", number_of_ports, i)
            for i in range(1, number_of_ports)
        ]

        # Now find the gradient of the data and divide by 2 for the capacitance
        # Take care to note that we are taking the gradient with respect to
        # angular frequency and not just frequency
        cap_data = Y_df[headers].apply(
            lambda col: np.gradient(col, AWR_analysis_windowed._angular_frequency(freqs))
        )

        # Add a frequency column
        cap_df = pd.concat([pd.DataFrame({"Freq": freqs}), cap_data], axis=1)
        # Replace ImYNM with Qubit # label
        cap_df.columns = ["Freq"] + [f"Qubit {i}" for i in range(1, number_of_ports)]
        # return the dataframe with the lowest frequency in the selected window
        return cap_df.iloc[0]

    ###
    # Takes a dataframe with admittance data of the imaginary part of YNM and returns the coupling capacitance
    # using a lumped element model (ie, the capacitance is the gradient of the imaginary admittance from the qubit to the
    # resonator port with respect to angular frequency and the value used is the value at the lowest frequency). Note that if there are N ports,
    # the first N/2 will be assumed to be the first set of capacitive elements (qubits or resonators) and the second N/2 will be the second set. We will find couplings from the first set to the second set
    # Input: Y_df: - Desc: A pandas dataframe with admittance data. Note, it should follow the format required by read_Admittance_Datafile:
    #                where the header is the following:    Freq | ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N
    #                Note that the first N-1 ports are the qubit ports and the last port is the resonator port
    #               - Type: pandas dataframe (header:String, data:float, Freq values in GHz, admittance in Ohms)
    #        freq_range: - Desc: optional frequency window. Defaults to the qubit window.
    #                    - Type: None, string key, or (min_freq, max_freq)
    # Output: - Desc: A pandas series with the following header: Freq | Coupling 1 | Coupling 2 | ... | Coupling N
    #         - Type: pandas series (header:String, data:float)
    @staticmethod
    def find_Lumped_Element_Coupling_Capacitance_Multiple(
        Y_df, freq_range="qubit", target_freq=None, search_half_width=None
    ):
        # Windowed version: filter first so the extracted coupling is from the selected low-frequency band.
        Y_df = AWR_analysis_windowed.filter_frequency_range(
            Y_df,
            freq_range=freq_range,
            target_freq=target_freq,
            search_half_width=search_half_width,
        )

        # Let's create a dataframe for the capcitances and a numpy array for frequencies
        Y_data = Y_df.drop(columns=["Freq"])
        freqs = np.array(Y_df["Freq"])

        ## Find the number of ports we are seeing, and raise a value error if the dataframe is
        ## not the correct shape and if there aren't a one to one relation between ports from one element to the next
        number_of_ports = np.sqrt(Y_data.shape[1] / 2)
        if not (number_of_ports / 2).is_integer():
            raise ValueError("capacitance dataframe is not the correct shape")
        number_of_ports = np.int64(number_of_ports)

        ## Now find the labels we want (ie, imaginary admittance from each readout resonator port to each qubit port)
        ## and create the dataframe of imaginary admittances.
        headers = []
        for i in range(1, int(number_of_ports / 2) + 1):
            j = i + int(number_of_ports / 2)
            headers.append(AWR_analysis_windowed._ynm_label("Im", i, j))

        # Now find the gradient of the data and divide by 2 for the capacitance
        # Take care to note that we are taking the gradient with respect to
        # angular frequency and not just frequency
        cap_data = Y_df[headers].apply(
            lambda col: np.gradient(col, AWR_analysis_windowed._angular_frequency(freqs))
        )
        # Replace ImYNM with Coupling # label
        cap_data.columns = [f"Coupling {i}" for i in range(1, int(number_of_ports / 2) + 1)]
        # return the dataframe with the lowest frequency in the selected window
        return np.abs(cap_data.iloc[0])

    @staticmethod
    def load_analysis_config(analysis_config=None):
        if analysis_config is None:
            return {}
        if isinstance(analysis_config, dict):
            return analysis_config
        with open(analysis_config, "r") as f:
            return json.load(f)

    @staticmethod
    def _config_value(config, keys, default=None):
        for key in keys:
            if key in config:
                return config[key]
        return default

    @staticmethod
    def _role_config(analysis_config=None, role=None):
        config = AWR_analysis_windowed.load_analysis_config(analysis_config)
        if not config or role is None:
            return {}

        role_config = {}
        if isinstance(config.get("roles"), dict) and isinstance(config["roles"].get(role), dict):
            role_config.update(config["roles"][role])
        if isinstance(config.get(role), dict):
            role_config.update(config[role])

        if isinstance(config.get("files"), dict) and role in config["files"]:
            role_config.setdefault("file", config["files"][role])
        if isinstance(config.get("ports"), dict) and role in config["ports"]:
            role_config.setdefault("ports", config["ports"][role])
        if isinstance(config.get("targets_GHz"), dict) and role in config["targets_GHz"]:
            role_config.setdefault("target_freq", config["targets_GHz"][role])
        if isinstance(config.get("target_freqs_GHz"), dict) and role in config["target_freqs_GHz"]:
            role_config.setdefault("target_freq", config["target_freqs_GHz"][role])

        width = config.get("search_half_width_GHz", config.get("search_half_width"))
        if isinstance(width, dict):
            if role in width:
                role_config.setdefault("search_half_width", width[role])
        elif width is not None:
            role_config.setdefault("search_half_width", width)

        return role_config

    @staticmethod
    def _ports_from_config(role_config, default=None):
        ports = AWR_analysis_windowed._config_value(
            role_config, ("ports", "port"), default
        )
        if ports is None:
            return default
        if isinstance(ports, (list, tuple, np.ndarray)):
            return [int(port) for port in ports]
        return [int(ports)]

    @staticmethod
    def _port_from_config(role_config, default=1):
        ports = AWR_analysis_windowed._ports_from_config(role_config, None)
        if ports:
            return ports[0]
        return default

    @staticmethod
    def _range_from_config(role_config, default=None):
        return AWR_analysis_windowed._config_value(
            role_config,
            ("freq_range", "frequency_range", "range", "range_GHz", "window_GHz"),
            default,
        )

    @staticmethod
    def _target_from_config(role_config, default=None):
        return AWR_analysis_windowed._config_value(
            role_config,
            ("target_freq", "target_freq_GHz", "target_GHz", "target"),
            default,
        )

    @staticmethod
    def _width_from_config(role_config, default=None):
        return AWR_analysis_windowed._config_value(
            role_config,
            ("search_half_width", "search_half_width_GHz", "half_width_GHz", "width"),
            default,
        )

    ###
    # Convenience workflow for a simple qubit-readout test structure:
    # read the qubit, resonator, and coupling admittance files; extract lumped
    # capacitances; create the scqubits transmon; and calculate fq, g, and chi.
    @staticmethod
    def analyze_simple_qubit_readout(
        q_file=None,
        r_file=None,
        qr_file=None,
        Ej=None,
        qubit_port=1,
        resonator_port=1,
        coupling_ports=(1, 2),
        qubit_range="qubit",
        coupling_range="qubit",
        resonator_range=None,
        readout_range="readout",
        mode_fallback="local_minimum",
        qubit_target_freq=None,
        resonator_target_freq=None,
        coupling_target_freq=None,
        search_half_width=None,
        analysis_config=None,
        resonator_role="readout",
        coupling_role="coupling",
    ):
        config = AWR_analysis_windowed.load_analysis_config(analysis_config)
        qubit_config = AWR_analysis_windowed._role_config(config, "qubit")
        resonator_config = AWR_analysis_windowed._role_config(config, resonator_role)
        coupling_config = AWR_analysis_windowed._role_config(config, coupling_role)
        if not coupling_config:
            coupling_config = AWR_analysis_windowed._role_config(
                config, f"qubit_{resonator_role}_coupling"
            )

        if Ej is None:
            Ej = config.get("Ej", config.get("Ej_GHz"))
        if Ej is None:
            raise ValueError("Ej must be provided directly or in analysis_config.")

        q_file = q_file or qubit_config.get("file")
        r_file = r_file or resonator_config.get("file")
        qr_file = qr_file or coupling_config.get("file")
        if q_file is None or r_file is None or qr_file is None:
            raise ValueError(
                "q_file, r_file, and qr_file must be provided directly or in analysis_config."
            )

        qubit_port = AWR_analysis_windowed._port_from_config(
            qubit_config, qubit_port
        )
        resonator_port = AWR_analysis_windowed._port_from_config(
            resonator_config, resonator_port
        )
        coupling_ports = AWR_analysis_windowed._ports_from_config(
            coupling_config, coupling_ports
        )
        if len(coupling_ports) < 2:
            raise ValueError("coupling_ports must contain at least two ports.")

        qubit_config_range = AWR_analysis_windowed._range_from_config(qubit_config)
        resonator_config_range = AWR_analysis_windowed._range_from_config(
            resonator_config
        )
        coupling_config_range = AWR_analysis_windowed._range_from_config(
            coupling_config
        )

        qubit_target_freq = AWR_analysis_windowed._target_from_config(
            qubit_config, qubit_target_freq
        )
        resonator_target_freq = AWR_analysis_windowed._target_from_config(
            resonator_config, resonator_target_freq
        )
        coupling_target_freq = AWR_analysis_windowed._target_from_config(
            coupling_config, coupling_target_freq
        )

        qubit_search_half_width = AWR_analysis_windowed._width_from_config(
            qubit_config, search_half_width
        )
        resonator_search_half_width = AWR_analysis_windowed._width_from_config(
            resonator_config, search_half_width
        )
        coupling_search_half_width = AWR_analysis_windowed._width_from_config(
            coupling_config, search_half_width
        )

        if qubit_config_range is not None:
            qubit_range = qubit_config_range

        if resonator_config_range is not None:
            resonator_range = resonator_config_range
        if resonator_range is None:
            resonator_range = None if resonator_target_freq is not None else readout_range

        if coupling_config_range is not None:
            coupling_range = coupling_config_range

        q_df = AWR_analysis_windowed.read_Admittance_Datafile(q_file)
        r_df = AWR_analysis_windowed.read_Admittance_Datafile(r_file)
        qr_df = AWR_analysis_windowed.read_Admittance_Datafile(qr_file)

        Cq = AWR_analysis_windowed.find_Lumped_Element_Qubit_Capacitance(
            q_df,
            nqubits=qubit_port,
            freq_range=qubit_range,
            target_freq=qubit_target_freq,
            search_half_width=qubit_search_half_width,
        )[f"Qubit {qubit_port}"]
        Ec = AWR_analysis_windowed.find_Charging_Energy(Cq)
        tmon = AWR_analysis_windowed.create_transmon(Ec=Ec, Ej=Ej, ncut=31, truncated_dim=31)

        mode = AWR_analysis_windowed.mode_parameters_from_port(
            r_df,
            port=resonator_port,
            freq_range=resonator_range,
            fallback=mode_fallback,
            target_freq=resonator_target_freq,
            search_half_width=resonator_search_half_width,
        )
        fr = mode["mode_frequency"]
        Cr = mode["C"]

        Cg = AWR_analysis_windowed.find_coupling_capacitance_between_ports(
            qr_df,
            coupling_ports[0],
            coupling_ports[1],
            freq_range=coupling_range,
            target_freq=coupling_target_freq,
            search_half_width=coupling_search_half_width,
        )
        fq = AWR_analysis_windowed.find_frequency(tmon)
        alpha = AWR_analysis_windowed.find_anharmonicity(tmon)
        g = AWR_analysis_windowed.find_g_transmon_resonator(tmon, Cg, Cq, fr, Cr)
        chi = AWR_analysis_windowed.find_Chi_transmon_resonator_perturbative(
            tmon, fr, Cg, Cq, Cr
        )

        return {
            "Cq": Cq,
            "Ec": Ec,
            "qubit_frequency": fq,
            "anharmonicity": alpha,
            "resonator_role": resonator_role,
            "resonator_frequency": fr,
            "readout_frequency": fr,
            "Cr": Cr,
            "Cg": Cg,
            "g": g,
            "chi": chi,
            "readout_mode_index": mode["index"],
            "readout_mode_ReY": mode["ReY"],
            "readout_mode_dImY_domega": mode["dImY_domega"],
        }


# Convenience alias so notebooks can do:
# from AWR_analysis_windowed import AWR_analysis
AWR_analysis = AWR_analysis_windowed
