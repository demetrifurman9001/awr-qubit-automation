import numpy as np
import scqubits as scq
import pandas as pd
from io import StringIO
import matplotlib.pyplot as plt
from matplotlib.pyplot import *
import matplotlib.collections as mcoll
import matplotlib.legend_handler as handler
e = 1.602176634e-19
hbar =  1.054571817e-34
h = 2*np.pi*hbar
"""
TO DO LIST:

- Add in a touchstone file check for read_Admittance_Datafile function
- make all methods static methods.
- Fix find_Chi_transmon_resonator
- In find_Chi_transmon_resonator_Koch, make an assertion that the matrix is symmetric
"""
class AWR_analysis:
    def __init__(self):
        pass
    
    ###
    # Creates a transmon object from scqubits pack age with the given Ec and Ej using scqubits
    # Input: Ec: - Desc: Charging energy of the transmon (GHz)
    #            - Type: float
    #        Ej: - Desc: Josephson energy of the transmon (GHz)
    #            - Type: float
    
    # Output: An scqubits transmon 
    ###
    def create_transmon(Ec, Ej, ng = 0.05, ncut = 31, truncated_dim = 31):
        return scq.Transmon(EJ = Ej, EC= Ec, ng = ng, ncut = ncut, truncated_dim=truncated_dim)
    
    ###
    # Given an scqubits transmon object,
    # this function finds the frequency of a qubit using 
    # the scqubits transmon function a
    # Input: transmon: - Desc: scqubits Transmon object
    # Output: - frequency of transmon (GHz), 
    #         - type: float
    def find_frequency(transmon):
        if(transmon._sys_type != "Transmon"):
            raise TypeError("Must be an Scqubits transmon object")
        return np.abs(transmon.eigenvals()[0]-transmon.eigenvals()[1])
    
    ###
    # Given an scqubits transmon object, 
    # this function finds the anharmonicity of the transmon
    # Input: transmon: - Desc: scqubits transmon object
    # Output:   - anharmonicty of the transmon (GHz), 
    #           - type: float
    def find_anharmonicity(transmon):
        # Check input type
        if(transmon._sys_type != "Transmon"):
            raise TypeError("Must be an Scqubits transmon object")

        # Find qubit fundamental frequencies
        f01 = AWR_analysis.find_frequency(transmon)
        f12 = np.abs(transmon.eigenvals()[1] - transmon.eigenvals()[2])

        # Find anharmonicity 
        alpha = f12-f01

        return alpha
    
    ### 
    # Given a capacitance value, this returns the corresponding
    # Charging energy in GHz
    # Input: C: - Desc: capacitance value (F)
    #           - Type: Float 
    # Output:  - Desc: charging energy given in GHz
    #          - Type: Float
    def find_Charging_Energy(C):
        return e**2/(2 * C)/h/1e9
    

    ###
    # We take a touchstone file from AWR with real/imaginary impedance values across a port
    # Now, we return a pandas dataframe that has a heading with real and imaginary values with frequency
    # Input: tfloc: - Desc: touchstone file location
    #                - Type: float
    # Output:        - Desc: Pandas dataframe with following heading:
    #                        Freq | ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N 
    #                        Extra notes: frequency given in GHz and admittance values in 1/Ohms 
    def read_Admittance_Datafile(tfloc):
        #Read in the touchstone file
        with open(tfloc, 'r') as f:
            lines = f.readlines()

        # Read lines that have frequency and admittance data
        data_lines = [line for line in lines if line.strip() and not line.lstrip().startswith(('#', '!'))]
        
        # Read in the lines that have the header in the touchstone file
        header_lines = [line for line in lines if line.strip() and line.lstrip().startswith(('!'))]
        
        # Clean up header and make it into a nice list 
        header = ''.join(header_lines[3:]).translate(str.maketrans('', '', "\t!\n")).split()

        # Clean up the data string by removing tabs or newlines and storing all the values in a numpy array.
        # I also made sure to enforce the float cast here
        data_str = ''.join(data_lines).translate(str.maketrans('', '', "\t!\n"))
        data = np.array(data_str.split()).astype('float')
        
        # I turn the 1D array into a 2D array with header number of columns and whatever the quotient 
        # number of rows. Since there should be the same number of entries for each admittance and frequency, 
        # I also do a check here and return an error if this is not true
        if(not len(data)/len(header).is_integer()):
            raise ValueError("The data file does not have the right number of entries")
        data = data.reshape(int(len(data)/len(header)), len(header))

        # Create our dataframe with the data and header and return it
        df = pd.DataFrame(data, columns=header)
        return df
    
    ###
    # Takes a dataframe with just data and gives the derivative with respect to x values
    # Input: data: - Desc: A pandas dataframe with some values
    #              - Type: pandas dataframe (float, header irrelevant)
    #           x: - Desc: domain of the dataframe values
    #              - Type: numpy array (floats) (length = # rows of df)
    # Output: - Desc: A dataframe that is the same shape as the data
    #         - Type: pandas dataframe (float, header same as data)
    ###
    def find_Derivative_Of_Dataframe(data, x):
        if(data.shape[0]!=x.size):
            raise ValueError("number of rows in data and length of x must match")
        return data.apply(lambda col: np.gradient(col, x))
    ###
    # Takes a dataframe with admittance data of YNM (where N<=10) and returns the imaginary YNN terms
    # Input: Y_df: - Desc: A pandas dataframe with admittance data. Note, it should follow the format required by read_Admittance_Datafile:
    #                where the header is the following:    ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N 
    #               - Type: pandas dataframe (header:String, data:float)
    # Output: - Desc: A pandas df with the following header: ImY11 | ImY22 |... |ImYN_N 
    #         - Type: pandas dataframe (header:String, data:float)
    def give_Im_YNN(Y_df, nports = 10):
        new_header = []
        for i in range(1, nports+1):
            if( i < 10):    
                new_header.append(f"ImY{i}{i}")
            else:
                new_header.append(f"ImY{i}_{i}")
            
        ImYNN = Y_df[new_header]
        return ImYNN
    ###
    # Takes a dataframe with admittance data of YNM (where N<=10) and returns the real YNN terms
    # Input: Y_df: - Desc: A pandas dataframe with admittance data. Note, it should follow the format required by read_Admittance_Datafile:
    #                where the header is the following:    ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N 
    #               - Type: pandas dataframe (header:String, data:float)
    # Output: - Desc: A pandas df with the following header: ReY11 | ReY22 |... | ReYN_N 
    #         - Type: pandas dataframe (header:String, data:float)
    def give_Re_YNN(Y_df, nports = 10):
        new_header = []
        for i in range(1, nports+1):
            if( i < 10):    
                new_header.append(f"ReY{i}{i}")
            else:
                new_header.append(f"ReY{i}_{i}")
            
        ReYNN = Y_df[new_header]
        return ReYNN
    ###
    # Takes a dataframe with admittance data of the imaginary part of YNN (where N<=10) and returns the qubit capacitance
    # using a lumped element model (ie, the capacitance is the gradient of the imaginary admittance at the qubit ports with respect to angular frequency
    # and the value used is the value at the lowest frequency)
    # Input: Y_df: - Desc: A pandas dataframe with admittance data. Note, it should follow the format required by read_Admittance_Datafile:
    #                where the header is the following:    Freq | ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N 
    #               - Type: pandas dataframe (header:String, data:float)
    # Output: - Desc: A pandas series with the following header: Freq | Qubit 1 | Qubit 2 | ... | Qubit N
    #         - Type: pandas series (header:String, data:float)
    def find_Lumped_Element_Qubit_Capacitance(Y_df, nqubits = 10):
        # Let's create a dataframe for the capcitances and a numpy array for frequencies
        Y_data = Y_df.drop(columns = ['Freq'])
        freqs = np.array(Y_df['Freq'])
        
        # First, let's only consider imaginary YNN admittance and drop off the other terms
        
        ## Find the number of ports we are seeing, and raise a value error if the dataframe is 
        ## not the correct shape
        number_of_ports = (nqubits)
        if(not number_of_ports.is_integer()):
            raise ValueError("capacitance dataframe is not the correct shape")
        number_of_ports = np.int64(number_of_ports)

        ## Now find the labels we want (ie, imaginary admittance from port to same port ground)
        ## and create the dataframe of imaginary admittances.
        new_header = ["Freq"]
        for i in range(1, number_of_ports+1):
            if( i < 10):    
                new_header.append(f"ImY{i}{i}")
            else:
                new_header.append(f"ImY{i}_{i}")
        
        ## Imaginary capacitances for qubit shunt capacitors (with frequency)
        ImYNN = Y_df[new_header]
        
        # Now find the gradient of the data for the capacitance
        # Take care to note that we are taking the gradient with respect to 
        # angular frequency and not just frequency 
        cap_data = ImYNN[new_header[1:]].apply(lambda col: np.gradient(col, 2*np.pi* freqs*1e9))

        # Add a frequency column
        cap_df = pd.DataFrame({'Freq': freqs})
        cap_df = pd.concat([cap_df, cap_data.reset_index(drop=True)], axis=1)

        # Replace ImYNN with Qubit # label
        qubit_label = ["Freq"]
        for i in range(1, number_of_ports+1):
            qubit_label.append(f"Qubit {i}")
        
        cap_df.columns = qubit_label

        # return the dataframe with the lowest frequency
        return cap_df.iloc[0]
    ###
    # Takes a dataframe with admittance data of the imaginary part of YNN (where N<=10) and returns the resonators' frequencies
    # Input: Y_df: - Desc: A pandas dataframe with admittance data. Note, it should follow the format required by read_Admittance_Datafile:
    #                where the header is the following:    Freq | ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N 
    #               - Type: pandas dataframe (header:String, data:float)
    # Output: - Desc: A pandas series with the following header: Freq | Resonator 1 | Resonator 2 | ... | Resonator N
    #         - Type: pandas series (header:String, data:float) 
    def find_Lumped_Element_Resonator_Freqency(Y_df, nqubits = 10):
        # Let's create a dataframe for the capcitances and a numpy array for frequencies
        Y_data = Y_df.drop(columns = ['Freq'])
        freqs = np.array(Y_df['Freq'])
        
        # First, let's only consider imaginary YNN admittance and drop off the other terms
        
        ## Find the number of ports we are seeing, and raise a value error if the dataframe is 
        ## not the correct shape
        number_of_ports = nqubits
        if(not number_of_ports.is_integer()):
            raise ValueError("capacitance dataframe is not the correct shape")
        number_of_ports = np.int64(number_of_ports)

        ## Now find the labels we want (ie, imaginary admittance from port to same port ground)
        ## and create the dataframe of imaginary admittances.
        new_header = ["Freq"]
        for i in range(1, number_of_ports+1):
            if( i < 10):    
                new_header.append(f"ImY{i}{i}")
            else:
                new_header.append(f"ImY{i}_{i}")
        
        ## Imaginary capacitances for qubit shunt capacitors (with frequency)
        ImYNN = Y_df[new_header]
        # Search for the mode frequencies (ie, the zero crossing) of the resonator
        res_mode_freqs = (ImYNN.drop(columns = "Freq").apply(lambda col: AWR_analysis.find_mode_freq_BBQ(freqs, col), axis = 0))

        #Create new header
        new_header = []
        for port in range(int(number_of_ports)):
            new_header.append(f"Resonator {port+1}")
        
        res_mode_freqs.columns = new_header

        return res_mode_freqs
    
    ###
    # Takes a dataframe with admittance data of the imaginary part of YNN (where N<=10) and returns the resonator capacitance
    # using a lumped element model (ie, the capacitance is the gradient of the imaginary admittance at the resonator ports with respect to angular frequency
    # and the value used is the value at the lowest frequency divided by 2)
    # Input: Y_df: - Desc: A pandas dataframe with admittance data. Note, it should follow the format required by read_Admittance_Datafile:
    #                where the header is the following:    Freq | ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N 
    #               - Type: pandas dataframe (header:String, data:float)
    # Output: - Desc: A pandas series with the following header: Freq | Qubit 1 | Qubit 2 | ... | Qubit N
    #         - Type: pandas series (header:String, data:float) 
    def find_Lumped_Element_Resonator_Capacitance(Y_df, nqubits = 10):
        # Let's create a dataframe for the capcitances and a numpy array for frequencies
        Y_data = Y_df.drop(columns = ['Freq'])
        freqs = np.array(Y_df['Freq'])
        
        # First, let's only consider imaginary YNN admittance and drop off the other terms
        
        ## Find the number of ports we are seeing, and raise a value error if the dataframe is 
        ## not the correct shape
        number_of_ports = nqubits
        if(not number_of_ports.is_integer()):
            raise ValueError("capacitance dataframe is not the correct shape")
        number_of_ports = np.int64(number_of_ports)

        ## Now find the labels we want (ie, imaginary admittance from port to same port ground)
        ## and create the dataframe of imaginary admittances.
        new_header = ["Freq"]
        for i in range(1, number_of_ports+1):
            if( i < 10):    
                new_header.append(f"ImY{i}{i}")
            else:
                new_header.append(f"ImY{i}_{i}")
        
        ## Imaginary capacitances for qubit shunt capacitors (with frequency)
        ImYNN = Y_df[new_header]
        # Search for the mode frequencies (ie, the zero crossing) of the resonator
        res_mode_freqs = (ImYNN.drop(columns = "Freq").apply(lambda col: AWR_analysis.find_mode_freq_BBQ(freqs, col), axis = 0))
        res_mode_indeces = ImYNN.drop(columns = "Freq").apply(lambda col: np.where(freqs == res_mode_freqs[col.name][0])).apply(lambda x: x[0])

        # Now find the gradient of the data for the capacitance
        # Take care to note that we are taking the gradient with respect to 
        # angular frequency and not just frequency 
        cap_data = ImYNN[new_header[1:]].apply(lambda col: np.gradient(col, 2*np.pi* freqs*1e9))

        # Create a header for the readout resonators:
        RR_header = []
        for i in range(1, number_of_ports+1):
            RR_header.append(f"Readout Resonator {i}")

        #Now, grab the index of the capacitance we want, assign the header, and divide by 2 to get the resonator capacitance
        caps = cap_data.apply(lambda col: col[res_mode_indeces[col.name][0]]/2).values
        cap_df = pd.DataFrame(np.array([caps]), columns=RR_header)

        return cap_df

    ###
    # Takes a dataframe with admittance data of the imaginary part of YNN (where N<=10) and returns the Purcell Decay of the qubit
    # using a lumped element model (ie, the capacitance is the gradient of the imaginary admittance at the qubit ports at low frequencies)
    # Input: Y_df: - Desc: A pandas dataframe with admittance data. Note, it should follow the format required by read_Admittance_Datafile:
    #                where the header is the following:    Freq | ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N 
    #               - Type: pandas dataframe (header:String, data:float)
    # Output: - Desc: A pandas series with the following header: Freq | Qubit 1 | Qubit 2 | ... | Qubit N
    #         - Type: pandas series (header:String, data:float) 
    def find_Lumped_Element_Qubit_Gamma(Y_df, transmon_freqs, Cg, Cq_sum, nqubits = 10):
        # Let's create a dataframe for the capcitances and a numpy array for frequencies
        IM_data = Y_df.drop(columns = ['Freq'])
        freqs = np.array(Y_df['Freq'])
        
        # First, let's only consider imaginary YNN admittance and drop off the other terms
        
        ## Find the number of ports we are seeing, and raise a value error if the dataframe is 
        ## not the correct shape
        number_of_ports = np.sqrt(IM_data.shape[1]/2)
        if(not number_of_ports.is_integer()):
            raise ValueError("capacitance dataframe is not the correct shape")
        number_of_ports = np.int64(number_of_ports)

        ## Now find the labels we want (ie, imaginary admittance from port to same port ground)
        ## and create the dataframe of imaginary admittances.
        im_header = ["Freq"]
        re_header = ["Freq"]
        for i in range(1, nqubits+1):
            if( i < 10):    
                im_header.append(f"ImY{i}{i}")
                re_header.append(f"ReY{i}{i}")
            else:
                im_header.append(f"ImY{i}_{i}")
                re_header.append(f"ReY{i}_{i}")
        
        ## Imaginary admittances for finding resonator capacitances (with frequency)
        ImYNN = Y_df[im_header]
        ## Real admittances for resistance
        ReYNN = Y_df[re_header]
        
        im11_header = ["Freq"]
        re11_header = ["Freq"]
        im12_header = ["Freq"]
        re12_header = ["Freq"]

        for i in range(1, nqubits+1):
            im11_header.append(f"ImY{nqubits+1}_{i}")
            re11_header.append(f"ReY{nqubits+1}_{i}")
            im12_header.append(f"ImY{nqubits+2}_{i}")
            re12_header.append(f"ReY{nqubits+2}_{i}")
        
        ## Imaginary admittances for finding resonator capacitances (with frequency)
        ImY11_N = Y_df[im11_header]
        ## Real admittances for resistance
        ReY11_N = Y_df[re11_header]
        
        ## Imaginary admittances for finding resonator capacitances (with frequency)
        ImY12_N = Y_df[im12_header]
        ## Real admittances for resistance
        ReY12_N = Y_df[re12_header]

        # # Search for the mode frequencies (ie, the zero crossing) of the qubit
        qubit_mode_indeces = transmon_freqs.apply(lambda freq: np.where(np.abs(freqs - freq) <= 0.5e-3)[0][0])

        # Now find the gradient of the data for the capacitance
        # Take care to note that we are taking the gradient with respect to 
        # angular frequency and not just frequency 
        cap_data = ImYNN[im_header[1:]].apply(lambda col: np.gradient(col, 2*np.pi* freqs*1e9))

        # Create a header for the readout resonators:
        RR_header = []
        for i in range(1, nqubits+1):
            RR_header.append(f"Qubit {i}")

        #Now, grab the index of the capacitance we want, assign the header, to get the qubit capacitance
        caps = cap_data.apply(lambda col: col[0]).values

        # Ohms, characteristic impedance of the system
        Z0 = 50  

        #Now, grab the real part of the impedance we want to find 
        reY11_N = ReY11_N[re11_header[1:]].apply(lambda col: col[qubit_mode_indeces.values[ReY11_N.columns.get_loc(col.name)-1]]).values
        imY11_N = ImY11_N[im11_header[1:]].apply(lambda col: col[qubit_mode_indeces.values[ImY11_N.columns.get_loc(col.name)-1]]).values
        Y11_N_abs = np.sqrt(reY11_N**2+imY11_N**2)

        reY12_N = ReY12_N[re12_header[1:]].apply(lambda col: col[qubit_mode_indeces.values[ReY12_N.columns.get_loc(col.name)-1]]).values
        imY12_N = ImY12_N[im12_header[1:]].apply(lambda col: col[qubit_mode_indeces.values[ImY12_N.columns.get_loc(col.name)-1]]).values
        Y12_N_abs = np.sqrt(reY12_N**2+imY12_N**2)
        
        #Calculate the admittance
        Y11 = Z0*(Y12_N_abs**2+Y11_N_abs**2)
        #Calculate the real part of the admittance
        reY11 = np.real(Y11) 

        purcell_decay = reY11/caps
        gamma = pd.DataFrame(np.array([purcell_decay]), columns=RR_header)

        return gamma

    ###
    # Takes a dataframe with admittance data of the imaginary part of YNN (where N<=10) and returns the kappa external coupling of the resonator
    # using a lumped element model (ie, the capacitance is the gradient of the imaginary admittance at the resonator ports with respect to angular frequency
    # and the value used is the value at the lowest frequency divided by 2)
    # Input: Y_df: - Desc: A pandas dataframe with admittance data. Note, it should follow the format required by read_Admittance_Datafile:
    #                where the header is the following:    Freq | ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N 
    #               - Type: pandas dataframe (header:String, data:float)
    # Output: - Desc: A pandas series with the following header: Freq | Qubit 1 | Qubit 2 | ... | Qubit N
    #         - Type: pandas series (header:String, data:float) 
    """
    to do:
    change the labeling for y12 and y11 because y11 is actually y12 and y12 is actually y13
    """
    def find_Lumped_Element_Resonator_Kappa(Y_df, nqubits = 10):
        # Let's create a dataframe for the capcitances and a numpy array for frequencies
        IM_data = Y_df.drop(columns = ['Freq'])
        freqs = np.array(Y_df['Freq'])
        
        # First, let's only consider imaginary YNN admittance and drop off the other terms
        
        ## Find the number of ports we are seeing, and raise a value error if the dataframe is 
        ## not the correct shape
        number_of_ports = nqubits
        if(not number_of_ports.is_integer()):
            raise ValueError("capacitance dataframe is not the correct shape")
        number_of_ports = np.int64(number_of_ports)

        ## Now find the labels we want (ie, imaginary admittance from port to same port ground)
        ## and create the dataframe of imaginary admittances.
        im_header = ["Freq"]
        re_header = ["Freq"]
        for i in range(1, nqubits+1):
            if( i < 10):    
                im_header.append(f"ImY{i}{i}")
                re_header.append(f"ReY{i}{i}")
            else:
                im_header.append(f"ImY{i}_{i}")
                re_header.append(f"ReY{i}_{i}")
        
        ## Imaginary admittances for finding resonator capacitances (with frequency)
        ImYNN = Y_df[im_header]
        ## Real admittances for resistance
        ReYNN = Y_df[re_header]

        # Search for the mode frequencies (ie, the zero crossing) of the resonator
        res_mode_freqs = (ImYNN.drop(columns = "Freq").apply(lambda col: AWR_analysis.find_mode_freq_BBQ(freqs, col), axis = 0))
        res_mode_indeces = ImYNN.drop(columns = "Freq").apply(lambda col: np.where(freqs == res_mode_freqs[col.name][0])).apply(lambda x: x[0])

        # Now find the gradient of the data for the capacitance
        # Take care to note that we are taking the gradient with respect to 
        # angular frequency and not just frequency 
        cap_data = ImYNN[im_header[1:]].apply(lambda col: np.gradient(col, 2*np.pi* freqs*1e9))

        # Create a header for the readout resonators:
        RR_header = []
        for i in range(1, number_of_ports+1):
            RR_header.append(f"Readout Resonator {i}")

        #Now, grab the index of the capacitance we want, assign the header, and divide by 2 to get the resonator capacitance
        caps = cap_data.apply(lambda col: col[res_mode_indeces[col.name][0]]/2).values

        ## Now find the labels we want (ie, imaginary admittance from port to same port ground)
        ## and create the dataframe of imaginary admittances.
        im11_header = ["Freq"]
        re11_header = ["Freq"]
        im12_header = ["Freq"]
        re12_header = ["Freq"]

        #Now, grab the real part of the impedance we want to find
        for i in range(1, nqubits+1):
            im11_header.append(f"ImY{nqubits+1}_{i}")
            re11_header.append(f"ReY{nqubits+1}_{i}")
            im12_header.append(f"ImY{nqubits+2}_{i}")
            re12_header.append(f"ReY{nqubits+2}_{i}")
                
        ## Imaginary admittances for finding resonator capacitances (with frequency)
        ImY11_N = Y_df[im11_header]
        ## Real admittances for resistance
        ReY11_N = Y_df[re11_header]
        
        ## Imaginary admittances for finding resonator capacitances (with frequency)
        ImY12_N = Y_df[im12_header]
        ## Real admittances for resistance
        ReY12_N = Y_df[re12_header]

    
        # Now find the gradient of the data for the capacitance
        # Take care to note that we are taking the gradient with respect to 
        # angular frequency and not just frequency 
        # cap_data = ImYNN[im_header[1:]].apply(lambda col: np.gradient(col, 2*np.pi* freqs*1e9))

        # Create a header for the readout resonators:
        RR_header = []
        for i in range(1, nqubits+1):
            RR_header.append(f"Qubit {i}")

        #Now, grab the index of the capacitance we want, assign the header, and divide by 2 to get the resonator capacitance
        # caps = cap_data.apply(lambda col: col[0]).values

        # Ohms, characteristic impedance of the system
        Z0 = 50  

        #Now, grab the real part of the impedance we want to find 
        reY11_N = ReY11_N[re11_header[1:]].apply(lambda col: col[res_mode_indeces.values[0][ReY11_N.columns.get_loc(col.name)-1]]).values
        imY11_N = ImY11_N[im11_header[1:]].apply(lambda col: col[res_mode_indeces.values[0][ImY11_N.columns.get_loc(col.name)-1]]).values
        Y11_N_abs = np.sqrt(reY11_N**2+imY11_N**2)

        reY12_N = ReY12_N[re12_header[1:]].apply(lambda col: col[res_mode_indeces.values[0][ReY12_N.columns.get_loc(col.name)-1]]).values
        imY12_N = ImY12_N[im12_header[1:]].apply(lambda col: col[res_mode_indeces.values[0][ImY12_N.columns.get_loc(col.name)-1]]).values
        Y12_N_abs = np.sqrt(reY12_N**2+imY12_N**2)
        
        #Calculate the admittance
        Y11 = Z0*(Y12_N_abs**2+Y11_N_abs**2)
        #Calculate the real part of the admittance
        reY11 = np.real(Y11) 
        #Calculate kappa's and store it in a dataframe
        kappa = pd.DataFrame(np.array([reY11/caps])/(2*np.pi), columns=RR_header)

        return kappa
    ###
    # Takes a dataframe with admittance data of the imaginary part of YNM and returns the coupling capacitance assuming multiple resonators and qubits
    # using a lumped element model (ie, the capacitance is the gradient of the imaginary admittance from the qubit to the
    # resonator port with respect to angular frequency and the value used is the value at the lowest frequency). Note that if there are N ports,
    # the first N/2 will be assumed to be the first set of capacitive elements (qubits or resonators) and the second N/2 will be the second set. We will find couplings from the first set to the second set
    # Input: Y_df: - Desc: A pandas dataframe with admittance data. Note, it should follow the format required by read_Admittance_Datafile:
    #                where the header is the following:    Freq | ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N 
    #                Note that the first N-1 ports are the qubit ports and the last port is the resonator port   
    #               - Type: pandas dataframe (header:String, data:float, Freq values in GHz, admittance in Ohms)
    # Output: - Desc: A pandas series with the following header: Freq | Coupling 1 | Coupling 2 | ... | Coupling N
    #         - Type: pandas series (header:String, data:float)
    def find_Lumped_Element_Coupling_Capacitance_Multiple(Y_df):
        # Let's create a dataframe for the capcitances and a numpy array for frequencies
        Y_data = Y_df.drop(columns = ['Freq'])
        freqs = np.array(Y_df['Freq'])
        
        # First, let's only consider imaginary YNN admittance and drop off the other terms
        
        ## Find the number of ports we are seeing, and raise a value error if the dataframe is 
        ## not the correct shape and if there aren't a one to one relation between ports from one element to the next
        number_of_ports = np.sqrt(Y_data.shape[1]/2)
        if(not (number_of_ports/2).is_integer()):
            raise ValueError("capacitance dataframe is not the correct shape")
        number_of_ports = np.int64(number_of_ports)

        ## Now find the labels we want (ie, imaginary admittance from each readout resonator port to each qubit port)
        ## and create the dataframe of imaginary admittances.
        new_header = ["Freq"]
        for i in range(1, int(number_of_ports/2)+1):
            j = i+int(number_of_ports/2)
            if( j < 10):    
                new_header.append(f"ImY{i}{j}")
            else:
                new_header.append(f"ImY{i}_{j}")
        
        ## Imaginary capacitances for qubit shunt capacitors (with frequency)
        ImYNM = Y_df[new_header]
        
        # Now find the gradient of the data and divide by 2 for the capacitance
        # Take care to note that we are taking the gradient with respect to 
        # angular frequency and not just frequency 
        cap_data = ImYNM[new_header[1:]].apply(lambda col: np.gradient(col, 2*np.pi* freqs*1e9))

        # Add a frequency column
        cap_df = pd.DataFrame()
        cap_df = pd.concat([cap_data.reset_index(drop=True)], axis=1)

        # Replace ImYNM with Coupling # label
        qubit_label = []
        for i in range(1, int(number_of_ports/2)+1):
            qubit_label.append(f"Coupling {i}")
        
        cap_df.columns = qubit_label

        # return the dataframe with the lowest frequency
        return np.abs(cap_df.iloc[0])
    ###
    # Takes a dataframe with admittance data of the imaginary part of YNM and returns the coupling capacitance between qubits and their associated resonator
    # using a lumped element model (ie, the capacitance is the gradient of the imaginary admittance from the qubit to the
    # resonator port with respect to angular frequency and the value used is the value at the lowest frequency).
    # Input: Y_df: - Desc: A pandas dataframe with admittance data. Note, it should follow the format required by read_Admittance_Datafile:
    #                where the header is the following:    Freq | ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N 
    #                Note that the first N-1 ports are the qubit ports and the last port is the resonator port   
    #               - Type: pandas dataframe (header:String, data:float, Freq values in GHz, admittance in Ohms)
    # Output: - Desc: A pandas series with the following header: Freq | Qubit 1 | Qubit 2 | ... | Qubit N
    #         - Type: pandas series (header:String, data:float)
    def find_Lumped_Element_Coupling_Capacitance(Y_df):
        # Let's create a dataframe for the capcitances and a numpy array for frequencies
        Y_data = Y_df.drop(columns = ['Freq'])
        freqs = np.array(Y_df['Freq'])
        
        # First, let's only consider imaginary YNN admittance and drop off the other terms
        
        ## Find the number of ports we are seeing, and raise a value error if the dataframe is 
        ## not the correct shape
        number_of_ports = np.sqrt(Y_data.shape[1]/2)
        if(not number_of_ports.is_integer()):
            raise ValueError("capacitance dataframe is not the correct shape")
        number_of_ports = np.int64(number_of_ports)

        ## Now find the labels we want (ie, imaginary admittance from bus resonator port to each qubit port)
        ## and create the dataframe of imaginary admittances.
        new_header = ["Freq"]
        for i in range(1, number_of_ports):
            if( number_of_ports < 10):    
                new_header.append(f"ImY{number_of_ports}{i}")
            else:
                new_header.append(f"ImY{number_of_ports}_{i}")
        
        ## Imaginary capacitances for qubit shunt capacitors (with frequency)
        ImYNM = Y_df[new_header]
        
        # Now find the gradient of the data and divide by 2 for the capacitance
        # Take care to note that we are taking the gradient with respect to 
        # angular frequency and not just frequency 
        cap_data = ImYNM[new_header[1:]].apply(lambda col: np.gradient(col, 2*np.pi* freqs*1e9))

        # Add a frequency column
        cap_df = pd.DataFrame({'Freq': freqs})
        cap_df = pd.concat([cap_df, cap_data.reset_index(drop=True)], axis=1)

        # Replace ImYNM with Qubit # label
        qubit_label = ["Freq"]
        for i in range(1, number_of_ports):
            qubit_label.append(f"Qubit {i}")
        
        cap_df.columns = qubit_label

        # return the dataframe with the lowest frequency
        return cap_df.iloc[0]
    

    ###
    # Takes a dataframe with admittance data of the imaginary part of YNM and returns the coupling capacitance between qubits
    # using a lumped element model (ie, the capacitance is the gradient of the imaginary admittance from the qubit to the
    # resonator port with respect to angular frequency and the value used is the value at the lowest frequency).
    # Input: Y_df: - Desc: A pandas dataframe with admittance data. Note, it should follow the format required by read_Admittance_Datafile:
    #                where the header is the following:    Freq | ReY11 | ImY11 | ReY12 | Im Y12 |...| ReY22 | ... |ImYN_N 
    #                Note that the first N-1 ports are the qubit ports and the last port is the resonator port   
    #               - Type: pandas dataframe (header:String, data:float, Freq values in GHz, admittance in Ohms)
    # Output: - Desc: A pandas series with the following header: Freq | Qubit 1 | Qubit 2 | ... | Qubit N
    #         - Type: pandas series (header:String, data:float)
    def find_Lumped_Element_Qubit_Coupling_Capacitance(Y_df):
        # Let's create a dataframe for the capcitances and a numpy array for frequencies
        Y_data = Y_df.drop(columns = ['Freq'])
        freqs = np.array(Y_df['Freq'])
        
        # First, let's only consider imaginary YNN admittance and drop off the other terms
        
        ## Find the number of ports we are seeing, and raise a value error if the dataframe is 
        ## not the correct shape
        number_of_ports = np.sqrt(Y_data.shape[1]/2)
        if(not number_of_ports.is_integer()):
            raise ValueError("capacitance dataframe is not the correct shape")
        number_of_ports = np.int64(number_of_ports)

        ## Now find the labels we want (ie, imaginary admittance from each qubit port to each other qubit port)
        ## and create the dataframe of imaginary admittances.

        new_header = ["Freq"]
        for i in range(1, number_of_ports):
            for j in range(1, number_of_ports):
                if(i < 10 and j < 10):    
                    new_header.append(f"ImY{i}{j}")
                else:
                    new_header.append(f"ImY{i}_{j}")

  
        
        ## Imaginary capacitances for qubit shunt capacitors (with frequency)
        ImYNM = Y_df[new_header]
        
        # Now find the gradient of the data and divide by 2 for the capacitance
        # Take care to note that we are taking the gradient with respect to 
        # angular frequency and not just frequency 
        cap_data = ImYNM[new_header[1:]].apply(lambda col: np.gradient(col, 2*np.pi* freqs*1e9))

        # Add a frequency column
        cap_df = pd.DataFrame({'Freq': freqs})
        cap_df = pd.concat([cap_df, cap_data.reset_index(drop=True)], axis=1)

        # Replace ImYNM with Qubit # label
        qubit_label = ["Freq"]
        for i in range(1, number_of_ports):
            for j in range(1, number_of_ports):
                qubit_label.append(f"Qubit {i} coupling Qubit {j}")
        
        cap_df.columns = qubit_label

        # return the dataframe with the lowest frequency
        return cap_df.iloc[0]
    

    ###
    # Given a transmon object, the coupling capacitance to the resonator, the qubit capacitance, the resonator frequency, and the sum of the resonator capacitance,
    # this function finds the coupling strength g between the transmon and the resonator.
    # Input: tmon: - Desc: An scqubits transmon object
    #            - Type: scqubits Transmon object
    #        Cg: - Desc: Coupling capacitance between the transmon and the resonator (F)
    #            - Type: float  
    #        Csum_q: - Desc: Effective qubit capacitance including resonator/gate contribution (F)
    #            - Type: float
    #        freq_r: - Desc: Resonator frequency (GHz)
    #                 - Type: float
    #        Csum_r: - Desc: Effective resonator capacitance including qubit/gate contribution (F)
    #                 - Type: float
    # Output: - Desc: Coupling strength g (GHz)
    #         - Type: float
    @staticmethod
    def find_g_transmon_resonator(tmon, Cg, Csum_q, freq_r, Csum_r):
        # Find the <g|N|e> matrix element
        N_ge01 = tmon.matrixelement_table("n_operator")[0][1]
        N_ge10 = tmon.matrixelement_table("n_operator")[1][0]

        # Make sure that matrix is symmetric
        assert N_ge10 - N_ge01 <= 1e-5, "Matrix elements are not equal!"

        wr = 2*np.pi*freq_r*1e9 # Convert frequency to angular frequency (rad/s)
        
        Beta = Cg/(Cg+Csum_q)

        V_0_rms = np.sqrt((hbar * wr) / (2 * Csum_r))  # RMS voltage of the resonator
        g_exact = (2*Beta*e*V_0_rms*N_ge01/hbar)/(2*np.pi) #GHz

        return g_exact/1e9
    ###
    # Given a transmon object, the resonator frequency, and the coupling strength g,
    # this function finds the transmon-resonator coupling strength Chi.
    # Input: tmon: - Desc: An scqubits transmon object
    #            - Type: scqubits Transmon object
    #        freq_r: - Desc: Resonator frequency (GHz)
    #                 - Type: float
    #        g: - Desc: Coupling strength between the transmon and the resonator (GHz)
    #           - Type: float
    # Optional inputs : res_first_transition: -Desc: the first eigenvalue index 
    #                   (starting from 0) of the resonator 1st transition (ie, energy it takes to put 
    #                   1 photon in the resonator when qubit in ground state)
    #                   res_second_transition: -Desc: the second eigenvalue index 
    #                   (starting from 0) of the resonator 2nd transition (ie, energy it takes to put 
    #                   1 photon in the resonator when qubit in 1st excited state)
    # Output: - Desc: Transmon-resonator coupling strength Chi (kHz)
    #         - Type: float
    @staticmethod
    def find_Chi_transmon_resonator_direct_diagonalization(tmon, freq_r, g, res_first_transition = 2, res_second_transition = 4):
        #Creates a resonator object with the given frequency
        res = scq.Oscillator(E_osc=freq_r)

        # Find the combined Hilbert space of the transmon and the resonator and extract eigenvalues
        transmon_resonator_hilbertspace = scq.HilbertSpace([tmon, res])

        transmon_resonator_hilbertspace.add_interaction(
            g = g,
            op1 = (tmon.n_operator(), tmon),
            op2 = (res.creation_operator() + res.annihilation_operator(), res)
        )

        eigenvalues, _ = transmon_resonator_hilbertspace.eigensys(evals_count=120)

        res_0_transition = (eigenvalues-eigenvalues[0])[res_first_transition]
        res_1_transition = (eigenvalues-eigenvalues[1])[res_second_transition]

        Chi_Num = res_1_transition-res_0_transition

        return Chi_Num*1e6 # in chi/2pi
    ###
    # Given a transmon object, the resonator frequency, and the coupling strength g,
    # this function finds the total dispersive shift: Chi. A slightly different method than
    # the one above, this method uses the matrix elements of the transmon number operator
    # to find the dispersive shift.
    # Input: tmon: - Desc: An scqubits transmon object
    #            - Type: scqubits Transmon object
    #        Cg: - Desc: Coupling capacitance between the transmon and the resonator (F)
    #            - Type: float  
    #        Csum_q: - Desc: Effective qubit capacitance including resonator/gate contribution (F)
    #            - Type: float
    #        freq_r: - Desc: Resonator frequency (GHz)
    #                 - Type: float
    #        Csum_r: - Desc: Effective resonator capacitance including qubit/gate contribution (F)
    #                 - Type: float
    # Output: - Desc: Transmon-resonator dispersive shift Chi (kHz)
    #         - Type: float
    def find_Chi_transmon_resonator_perturbative(tmon, freq_r, Cg, Csum_q, Csum_r):
        # Finds matrix elements of the transmon number operator
        N_ge01 = tmon.matrixelement_table("n_operator")[0][1]
        N_ge12 = tmon.matrixelement_table("n_operator")[1][2]

        #Angular frequency of the resonator in rad/s
        wr = 2*np.pi*freq_r *1e9

        # RMS voltage of the resonator
        V_0_rms = np.sqrt((hbar * wr) / (2 * Csum_r))  

        # Beta Parameter
        Beta = Cg/(Cg+Csum_q)

        #g's for excited and ground state transitions
        g01 = 2*Beta*e*V_0_rms*N_ge01/hbar
        g12 = 2*Beta*e*V_0_rms*N_ge12/hbar

        # Frequencies for excited and ground state transitions
        f01 = np.abs(tmon.eigenvals()[0] - tmon.eigenvals()[1])*1e9
        f12 = np.abs(tmon.eigenvals()[1] - tmon.eigenvals()[2])*1e9

        w01 = 2*np.pi*f01
        w12 = 2*np.pi*f12

        X01 = (g01**2)/(w01-wr)
        X12 = (g12**2)/(w12-wr)

        X = X01 - X12/2
        return 2 * X/(2 * np.pi)/1e3# in chi/2pi
    
    # Import files for blackbox quantization analysis
    # Input: f_name_im_admittance: - Desc: File name of imaginary admittance data
    #                              - Type: String
    #        Sep: - Desc: delimeter in csv file
    #             - Type: String
    #        f_name_re_admittance: - Desc: File name of real admittance data. Must have same frequency range as imaginary admittance data
    #                              - Type: String
    #        unit_conversion: - Desc: conversion factor for units of frequency. E.g., automatically assumed as GHz, so multiplied by 1e9
    #                         - Type: float
    # Output: - Desc: list with frequencies [Hz], Im Y_11, and Re Y_11
    #         - Type: list of arrays
    def get_data_BBQ(f_name_im_admittance, f_name_re_admittance,Sep = '\t',unit_conversion = 1e9):
        #Get frequencies
        freq = np.array(pd.read_csv(f_name_im_admittance,sep=Sep))[:,0]*unit_conversion
        
        #Get admittance
        Y_11_im = np.array(pd.read_csv(f_name_im_admittance,sep = Sep))[:,1]
        Y_11_re = np.array(pd.read_csv(f_name_re_admittance,sep = Sep))[:,1]

        return freq,Y_11_im, Y_11_re
    
    ###
    # Add Junction elements (Yj) to Y11 get Y(omega)
    # Input: freq: - Desc: list of ordinary frequencies (Hz)
    #               - Type: array
    #        Y_11_im: - Desc: imaginary Y11 data
    #                 - Type: array
    #        Y_11_re: - Desc: real Y11 data
    #                 - Type: array
    #        Lj: - Desc: chosen Lj value
    #            - Type: float
    #        Cj: - Desc: chosen Cj value (auto set to 1 ff)
    #            - Type: float
    # Output: - Desc: imaginary admittance, real admittance
    #         - Type: list of arrays
    def add_Junction_elements_BBQ(freq,Y_11_im,Y_11_re, Lj, Cj = 1e-15):
        #Find Yj
        omega = freq*2*np.pi
        Yj = 1j*omega*Cj+1/(1j*omega*Lj)

        #Add Yj to Y11
        Y_im = Y_11_im + np.imag(Yj)
        Y_re = Y_11_re + np.real(Yj)

        return Y_im, Y_re
    
    ###
    # Find imaginary admittance derivatives
    # Input: omega: - Desc: array of angular frequencies
    #               - Type: array
    #        Y_im: - Desc: array of Y imaginary data
    #              - Type: array
    # Output: - Desc: list of Im Y'(omega)
    #         - Type: array
    def find_derivative_BBQ(freq,Y_im):
        deriv = np.gradient(Y_im,freq*2*np.pi)
        return deriv
    
    ###
    # Finding zeros of a function
    # Input: x: - Desc: x values
    #           - Type: array
    #        y: - Desc: y values
    #           - Type: array
    #        tol: - Desc: distance from x axis to be considered a "zero"
    #             - Type: float
    # Output: - Desc: list of zeros
    #         - Type: array
    def find_zeros_near(x, y, tol=1e-7):
        zeros = []
        for i in range(1, len(y)):
            if abs(y[i]) < tol:
                zeros.append(x[i])
            elif y[i-1]*y[i] < 0:
                if abs(y[i]) < abs(y[i-1]):
                    zeros.append(x[i])
                else:
                    zeros.append(x[i-1])

        return np.array(zeros)
    
    ###
    # Find frequencies of modes from admittance data. NOTE: when calling this function, you will likely have to manually pick out the frequencies from the outputted array
    # Input: freq: - Desc: Df with header: "Freq"
    #              - Type: pandas df
    #        Y_im: - Desc: Y_im dataframe 
    #              - Type: pandas df, note, needs to have same number of rows as freq
    # Output: - Desc: dataframe with mode indeces as one column and frequencies in the next
    #         - Type: pandas dataframe
    def find_mode_freq_BBQ_df(freq, Y_im, tol = 1e-5):
        # Use numpy's roots finding for sign changes (zero crossings)
        Y_im = np.asarray(Y_im)
        mode_indices = np.where(np.diff(np.sign(Y_im))>0)[0]
        return freq[mode_indices]
        ###
   


    ###
    # Find frequencies of modes from admittance data
    # Input: freq: - Desc: array of ordinary frequencies (Hz)
    #              - Type: array
    #        Y_im: - Desc: Y_im data
    #              - Type: array
    # Output: - Desc: list of frequencies of modes (ordinary units)
    #         - Type: array
    def find_mode_freq_BBQ(freq, Y_im):
        m = np.empty(0)
        i = 0
        while(i<len(freq)-1):
            if(Y_im[i]<0 and Y_im[i+1] > 0):
                m = np.append(m,freq[i+1])
                i = i + 10 # If there is noise in the data, it might cross zero multiple times
            else:
                i = i + 1
        return m
    ###
    # Plot Im Y
    # Input: freq: - Desc: array of frequencies (input as Hz, plots in GHz)
    #              - Type: array
    #        Y_im: - Desc: Y_im data
    #              - Type: array
    #        plot_deriv: - Desc: choose whether to plot the derivative of Im Y
    #                    - Type: boolean
    #        Y_im_prime: - Desc: derivative data (Im Y')
    #                    - Type: array
    # Output: no return, but plots the data
    def plot_Y_im_BBQ(freq,Y_im, mode_freq, plot_deriv = False,Y_im_prime = np.array([])):
        fig, ax = plt.subplots(figsize=(7, 4))
        plt.hlines(0,1,10,linestyles='--',linewidth=.5,color='purple')
        for i in range(len(mode_freq)):
            plt.vlines(mode_freq[i]/1e9,-1,1, linestyles = '--', linewidth = 1.0)
        plt.scatter(freq/1e9, Y_im,color = 'firebrick', label = 'Im$ Y$',s=.1)
        plt.title("Imaginary Admittance")
        if(plot_deriv):
            plt.scatter(freq/1e9,Y_im_prime*1e8,color='lime',label='Im$Y\' \\times 10^8$',s=.1) #Multiplied by 1e8 for visualization
        ax.set_ylim([-0.05, 0.05])
        ax.set_xlim([freq[0]/1e9,freq[-1]/1e9])
        ax.legend(handler_map={mcoll.PathCollection: handler.HandlerPathCollection(sizes=[30])})
        ax.set_xlabel(r'Freq [GHz]', fontsize  = 11)
        ax.set_ylabel(r'$\text{Im}(Y)$ [$\Omega^{-1}$]', fontsize  = 11)
        plt.tight_layout()
        plt.show()

    ###
    # Calculate effective capacitance of a mode
    # Input: freq: - Desc: array of ordinary frequencies (Hz)
    #               - Type: array
    #        Y_im_prime: - Desc: derivative of imaginary admittance
    #                       - Type: array
    #        mode_frequency: - Desc: frequency (ordinary units/Hz) of the mode you are finding the effective C of
    #                        - Type: float
    # Output: - Desc: capacitance (F)
    #         - Type: float       
    def effective_capacitance_BBQ(freq, Y_im_prime, mode_frequency):
        mode_index = np.where(freq == mode_frequency)
        deriv_at_mode = Y_im_prime[mode_index]
        C = deriv_at_mode/2
        return(C)
    
    ###
    # Calculate effective inductance of a mode
    # Input: freq: - Desc: array of ordinary frequencies (Hz)
    #              - Type: array
    #        Y_im_prime: - Desc: derivative of imaginary admittance
    #                       - Type: array
    #        mode_frequency: - Desc: frequency (ordinary units/Hz) of the mode you are finding the effective L of
    #                        - Type: float
    # Output: - Desc: inductance (H)
    #         - Type: float       
    def effective_inductance_BBQ(freq, Y_im_prime, mode_frequency):
        mode_index = np.where(freq == mode_frequency)
        mode_omega = mode_frequency*2*np.pi

        deriv_at_mode = Y_im_prime[mode_index]
        L = 2/(mode_omega**2 * deriv_at_mode)
        return(L)
    
    ###
    # Calculate effective impedance of a mode
    # Input: eff_C: - Desc: effective capacitance (F)
    #               - Type: float
    #        eff_L: - Desc: effective inductance (L)
    #               - Type: float
    # Output: - Desc: effective impedance (Ohm)
    #         - Type: float
    def effective_impedance_BBQ(eff_C,eff_L):
        Z = np.sqrt(eff_L/eff_C)
        return(Z)
    
    ###
    # Find Ej/Ec
    # Input: Lj: - Desc: inductance of the junction (H)
    #            - Type: float
    #        qubit_eff_C: -Desc: effective capacitance of the first mode (F)
    #                    - Type: float
    # Output: - Desc: Ej/Ec
    #         - Type: float
    def Ej_over_Ec_BBQ(Lj,qubit_eff_C):
        Ej = (h/(2*e))**2/(4*np.pi**2*Lj) 
        Ec = e**2/(2*qubit_eff_C)
        return Ej/Ec
        
    ###
    # Find kappa/2pi
    # Input: freq: - Desc: list of frequencies (Hz)
    #              - Type: array
    #        Y_im_prime: - Desc: derivative of Im Y
    #                    - Type: array
    #        Y_re: - Desc: real admittance data
    #              - Type: array
    #        mode_frequency: - Desc: frequency (Hz) of the mode
    #                        - Type: float
    # Output: - Desc: kappa/2pi value (Hz)
    #         - Type: list
    def find_kappa_BBQ(freq, Y_im_prime, Y_re, mode_frequency):
        mode_index = np.where(freq == mode_frequency)[0][0]
        Q = (2*np.pi*mode_frequency)*Y_im_prime[mode_index]/(2*Y_re[mode_index])
        T_1 = Q/(2*np.pi*mode_frequency)
        kappa = 1/T_1/(2*np.pi)
        return kappa
    ###
    # Find kappa/2pi given dataframes
    # Input: freq: - Desc: list of frequencies (Hz)
    #              - Type: array
    #        Y_im_prime: - Desc: derivative of Im Y
    #                    - Type: array
    #        Y_re: - Desc: real admittance data
    #              - Type: array
    #        mode_frequency: - Desc: frequency (Hz) of the mode
    #                        - Type: float
    # Output: - Desc: kappa/2pi value (Hz)
    #         - Type: list
    def find_kappa_BBQ_df(Y_im_prime, Y_re, mode_frequency):
        Q = (2*np.pi*mode_frequency)*Y_im_prime/(2*Y_re)
        T_1 = Q/(2*np.pi*mode_frequency)
        kappa = 1/T_1/(2*np.pi)
        return kappa
    ###
    # Find Lamb shift corrections for a set of modes
    # Input: C_p: - Desc: array of effective capacitances
    #             - Type: array
    #        L_p: - Desc: array of effective inductances
    #             - Type: array
    #        Lj: - Desc: junction inductance
    #            - Type: float
    # Output: - Desc: array of lamb shift corrections
    #         - Type: array
    def find_Lamb_shift_BBQ(C_p,L_p,Lj):
        delta_p = np.array([])
        for L,C in zip(L_p,C_p):
            d = -e**2/(2*Lj)*(sum(np.sqrt(L/C)*np.sqrt(L_p/C_p)) - L/(2*C))/h
            delta_p = np.append(delta_p,d)
        return delta_p
    ###
    # Apply lamb shift to modes
    # Input: mode_freq: - Desc: array of frequencies (Hz) of the modes
    #                   - Type: array
    #        lamb_shift: - Desc: array of lamb shift corrections (Hz)
    #                    - Type: array
    # Output: - Desc: array of lamb-shifted frequencies (Hz)
    #          - Type:  array
    def apply_Lamb_shift_BBQ(mode_freq,lamb_shift):
        return mode_freq + lamb_shift
    ###
    # Find matrix of Chi's/anharmonicity
    # Input: C_p: - Desc: array of effective capacitances
    #             - Type: array
    #        L_p: - Desc: array of effective inductances
    #             - Type: array
    #        Lj: - Desc: junction inductance
    #            - Type: float
    #        mode_freq: - Desc: frequencies (Hz) of modes
    #                   - Type: array
    # Output: - Desc: matrix where diagonal terms are anharmonicities, non-diagonal terms are chi's
    #         - Type: Array of arrays
    def find_chi_matrix_BBQ(C_p,L_p,Lj,mode_freq):
        chi_pp = np.zeros([2,2])
        for i,(L,C) in enumerate(zip(L_p,C_p)):
            chi_pp[i][i] = -e**2/(2*Lj)* (L/C)/h
        for i,(L,C) in enumerate(zip(L_p,C_p)):
            for j in range(len(mode_freq)):
                if j==i:
                    pass
                else:
                    chi_pp[i][j] = -2*np.sqrt(chi_pp[i][i]*chi_pp[j][j])
        return(chi_pp)
    ###
    # Extract anharmonicities
    # Input: chi_matrix - Desc: chi matrix found in find_chi_matrix_BBQ
    #                   - Type: array of arrays
    # Output: - Desc: anharmonicities of each mode
    #         - Type: array
    def get_alphas_BBQ(chi_matrix):
        return np.diag(chi_matrix)         
    ###
    # Extract chi
    # Input: chi_matrix - Desc: chi matrix found in find_chi_matrix_BBQ
    #                   - Type: array of arrays
    # Output: - Desc: anharmonicities of each mode
    #         - Type: array
    def get_chi_BBQ(chi_matrix):
        return chi_matrix[0][1]
    ###
    # Runs complete BBQ analysis. 
    # Input: f_name_im_admittance: imaginay admittance of 

    def complete_analysis_BBQ(f_name_im_admittance, f_name_re_admittance,Lj, Cj, Sep = '\t', freq_unit_conversion = 1e9):
        data = AWR_analysis.get_data_BBQ(f_name_im_admittance,f_name_re_admittance, Sep, freq_unit_conversion) 
        freq = data[0]
        Y_Im_11 = data[1]
        Y_Re_11 = data[2]
        Y_full = AWR_analysis.add_Junction_elements_BBQ(freq, Y_Im_11, Y_Re_11, Lj, Cj)
        Y_Im = Y_full[0]
        Y_Re = Y_full[1]
        Y_Im_prime = AWR_analysis.find_derivative_BBQ(freq,Y_Im)
        mode_freq = np.array([AWR_analysis.find_mode_freq_BBQ(freq,Y_Im)[0],AWR_analysis.find_mode_freq_BBQ(freq,Y_Im)[-1]])
        C_p = []
        C_p = np.append(C_p,AWR_analysis.effective_capacitance_BBQ(freq,Y_Im_prime,mode_freq[0]))
        C_p = np.append(C_p,AWR_analysis.effective_capacitance_BBQ(freq,Y_Im_prime,mode_freq[1]))
        L_p = []
        L_p = np.append(L_p,AWR_analysis.effective_inductance_BBQ(freq,Y_Im_prime,mode_freq[0]))
        L_p = np.append(L_p,AWR_analysis.effective_inductance_BBQ(freq,Y_Im_prime,mode_freq[1]))

        kappa = AWR_analysis.find_kappa_BBQ(freq,Y_Im_prime, Y_Re, mode_freq[-1])
        lamb_shift = AWR_analysis.find_Lamb_shift_BBQ(C_p,L_p,Lj)
        corrected_freq = AWR_analysis.apply_Lamb_shift_BBQ(mode_freq,lamb_shift)
        chi_matrix = AWR_analysis.find_chi_matrix_BBQ(C_p,L_p,Lj,mode_freq)
        anharmonicity = AWR_analysis.get_alphas_BBQ(chi_matrix)[0]
        chi = AWR_analysis.get_chi_BBQ(chi_matrix)
        return 'Resonator Frequency [GHz]: ' + str(corrected_freq[-1]/1e9) + '\nkappa/2pi [kHz]: ' + str(kappa/1e3) + '\nAnharmonicity [MHz]: ' + str(anharmonicity/1e6) + '\nChi [kHz]: ' + str(chi/1e3)
     ###
    # get coupling constant g between modes q and p
    # Input: chi - Desc: chi (Hz)
    #            - Type: float
    #        mode_freq_q, mode_freq_p - Desc: frequencies of the two modes (Hz, ordinary frequency)
    #                                 - Type: floats
    #        alpha_p: - Desc: anharmonicity of the mode (Hz)
    #                 - Type: float
    def get_g_BBQ(chi,  mode_freq_q,mode_freq_p,alpha_p):
        delta = np.abs(mode_freq_q  - mode_freq_p)
        g = np.sqrt((chi/2)*delta * (delta - alpha_p)/alpha_p )
        return g
        
    

#### Test data
# C = 4.842e-14
# Ej = 20
# Ec = AWR_analysis.find_Charging_Energy(C)
# tmon = AWR_analysis.create_transmon(Ec=Ec, Ej = Ej, ncut=100)
# print(f"frequency: {AWR_analysis.find_frequency(tmon)} GHz")
# print(f"anharmonicity: {AWR_analysis.find_anharmonicity(tmon)*1000} MHz")
# print(f"Ej/Ec: {Ej/Ec}")
# print(AWR_analysis.read_Admittance_Datafile("QLRO_bus_resonator_chip\Qubits_Impedance.s10p"))