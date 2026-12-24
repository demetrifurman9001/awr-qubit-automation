import numpy as np

from dxfwrite import DXFEngine as dxf
from dxfwrite import const
from dxfwrite.vector2d import vadd

import maskLib.MaskLib as m
from maskLib.microwaveLib import CPW_taper, Strip_wiggles, CPW_straight, CPW_bridge, CPW_stub_open, CPW_bend, CPW_wiggles, CPW_bus, CPW_rect_taper, CPW_launcher, CPW_launcher_MIT_LL, Inductor_wiggles,Strip_straight,Strip_taper,Strip_pad, Airbridge, Strip_straight
from maskLib.resonatorLib import JellyfishResonator
from maskLib.Entities import InsideCurve, RoundRect
from maskLib.qubitLib import Rectanglemon
import os
import json
import math
"""
TO-DO:

Clean up fluxline code
"""




class QLRO_bus_resonator(m.ChipLL_20port): # Inherits from 20 port MITLL chip
    # Define class constants and other class variables here
    WIRE_BOND_PAD_LENGTH_um = 200  # Length of the launchpad in micrometers
    WIRE_BOND_PAD_WIDTH_um = 160   # Width of the launchpad in micrometers
    PORT_SUPPORT_LAYER = "PORT_SUPPORT"
    PORT_SUPPORT_EM_LAYER = 3



    def __init__(self, wafer, chipID, layer, jsonLoc="QLRO_bus_resonator.json"):
        # Get the directory of the current file
        current_dir = os.path.dirname(os.path.abspath(__file__))
        json_path = os.path.join(current_dir, jsonLoc)

        # Read the JSON file in the folder that contains different parameters for the chip
        with open(json_path, 'r') as f:
            self.config = json.load(f)
        
        #Initialize universal parameters from JSON file
        try:
            self.number_of_qubits = self.config['universal_properties']['number_of_qubits']
            self.TOL_LENGTH_X = self.config['universal_properties']['x_dim_eff']
            self.TOL_LENGTH_Y = self.config['universal_properties']['y_dim_eff']
            self.CPW_WIDTH = self.config['universal_properties']['cpw_width']
            self.CPW_GAP = self.config['universal_properties']['cpw_gap']
            self.qubit_type = self.config['universal_properties']['qubit_type']
        except KeyError as e:
            raise KeyError(f"The JSON file must contain {e} key.")
        
        # Get parameters from the bus resonator to set the two rectangles
        # at corner of bus that prevent drc errors with readout resonators
        try:
            bus_params = self.config['bus_resonator']
            bus_width = bus_params['jellyfish_width']
            bus_height = bus_params['jellyfish_height']
            down_dist = bus_params['distance_from_middle']
            pl_gap = bus_params['plate_gap']
            moat_width = bus_params['moat_width']
            readout_params = self.config['readout_resonators']
            hammer_length = readout_params['hammer_length']

        except KeyError as e:
            raise KeyError(f"The JSON file must contain {e} key.")
        
        # Get feedline/input and output capacitor params
        try:
            feed_params = self.config['feedline']
            using_purcell = feed_params["using_purcell"]
            purcell_params = feed_params["purcell_params"]
            in_cap_params = feed_params['input_cap_params']
            out_cap_params = feed_params['output_cap_params']

        except KeyError as e:
            raise KeyError(f"The JSON file must contain {e} key.")
        # Initialize the parent class with user-specified wafer, chipId, layer, and defaults (optional)
        super().__init__(wafer=wafer,
                         chipID=chipID,
                         layer=layer,
                         defaults=self.config.get('defaults', {'w':self.CPW_WIDTH, 's':self.CPW_GAP, 'radius':50}))
        
        #Set the working metal layer to be BUSMAIN
        for structure in self.structures:
            structure.layer = 'BUSMAIN'
            # CPW_launcher_MIT_LL(self, structure)

        self.layer = 'BUSMAIN'  # Set the layer for the chip to BUSMAIN
        self.awr_port_map = {
            "schema": "photonicmatter.awr_port_map.v1",
            "source": "masklib_port_support",
            "units": "um",
            "coordinate_frame": "centered_gds_cell",
            "metal_patches": [],
            "ports": [],
            "warnings": []
        }

        #Create the launchpads for the chip
        self.launchpads = self.create_launchpads(self.number_of_qubits)
        
        #Top left cutout
        self.add(RoundRect([0,5000-100],300,100,layer="BUSMAIN",radius=0,roundCorners=[0,0,0,0]))


        # Grab feedline launchpads
        s_fl_L = self.structures[self.launchpads['feedline']['f_L']]
        s_fl_R = self.structures[self.launchpads['feedline']['f_R']]


        # Create feedline (purcell)
        feedline_R = self.create_feedline(s_fl_L, s_fl_R, feed_params)

        #Create the bus resonator for the chip
        self.bus = self.create_bus_resonator()

        #Manually create rectangles to cut off the divots between the readout 
        # resonator and the bus resonator that cause MIT LL DRC failures
        middle_coords = np.array([2500, 2500])
        if(self.config['universal_properties']['remove_divots']==True):
            self.add(RoundRect(middle_coords + np.array([-bus_width/2-17,-down_dist+moat_width+hammer_length]),47,20,layer="BUSMAIN",radius=0))
            self.add(RoundRect(middle_coords + np.array([bus_width/2-30, -down_dist+moat_width+hammer_length]),47,20,layer="BUSMAIN",radius=0))

        #Create the qubits for the chip
        self.qubits = self.create_qubits()

        #Create readout resonators for the chip

        self.readout_resonators = self.create_readout_resonators(self.bus, feedline_R)
        
        #Create the SQUID loops for the chip
        self._create_squid_loops()

        # Create fluxlines
        self.fluxlines= self._create_fluxlines()

    @staticmethod
    def _round_um(value):
        return round(float(value), 6)

    def _to_centered_gds_xy(self, point):
        return [
            self._round_um(point[0] - self.width / 2),
            self._round_um(point[1] - self.height / 2)
        ]

    def _rotated_stub_point(self, start, direction_deg, forward_um, lateral_um):
        theta = math.radians(direction_deg)
        return [
            float(start[0]) + forward_um * math.cos(theta) - lateral_um * math.sin(theta),
            float(start[1]) + forward_um * math.sin(theta) + lateral_um * math.cos(theta)
        ]

    def _stub_support_geometry(self, start, direction_deg, length_um, width_um, edge_name="end"):
        half_width = width_um / 2
        raw_corners = [
            self._rotated_stub_point(start, direction_deg, 0, -half_width),
            self._rotated_stub_point(start, direction_deg, length_um, -half_width),
            self._rotated_stub_point(start, direction_deg, length_um, half_width),
            self._rotated_stub_point(start, direction_deg, 0, half_width)
        ]
        corners = [self._to_centered_gds_xy(point) for point in raw_corners]
        xs = [point[0] for point in corners]
        ys = [point[1] for point in corners]

        if edge_name == "upper":
            edge_raw = [
                self._rotated_stub_point(start, direction_deg, 0, half_width),
                self._rotated_stub_point(start, direction_deg, length_um, half_width)
            ]
        elif edge_name == "lower":
            edge_raw = [
                self._rotated_stub_point(start, direction_deg, 0, -half_width),
                self._rotated_stub_point(start, direction_deg, length_um, -half_width)
            ]
        else:
            edge_forward = length_um if edge_name == "end" else 0
            edge_raw = [
                self._rotated_stub_point(start, direction_deg, edge_forward, -half_width),
                self._rotated_stub_point(start, direction_deg, edge_forward, half_width)
            ]
        edge = [self._to_centered_gds_xy(point) for point in edge_raw]
        if abs(edge[0][1] - edge[1][1]) < 1e-6 and edge[0][0] > edge[1][0]:
            edge = [edge[1], edge[0]]
        elif abs(edge[0][0] - edge[1][0]) < 1e-6 and edge[0][1] > edge[1][1]:
            edge = [edge[1], edge[0]]

        return {
            "polygon_um": corners,
            "rectangle_um": {
                "x_um": self._round_um(min(xs)),
                "y_um": self._round_um(min(ys)),
                "width_um": self._round_um(max(xs) - min(xs)),
                "height_um": self._round_um(max(ys) - min(ys))
            },
            "edge_segment_um": {
                "x1": edge[0][0],
                "y1": edge[0][1],
                "x2": edge[1][0],
                "y2": edge[1][1]
            }
        }

    def _add_jj_port_support(self, qubit_num, side, start, direction_deg, length_um, width_um, port_number):
        patch_name = f"Q{qubit_num}_jj_{side}_support"
        port_name = f"Q{qubit_num}_jj_{side}_port"

        self.add(
            RoundRect(
                tuple(start),
                length_um,
                width_um,
                0,
                roundCorners=[0, 0, 0, 0],
                valign=const.MIDDLE,
                rotation=direction_deg,
                layer=self.PORT_SUPPORT_LAYER
            )
        )

        geometry = self._stub_support_geometry(
            start,
            direction_deg,
            length_um,
            width_um,
            edge_name="end"
        )
        self.awr_port_map["metal_patches"].append({
            "name": patch_name,
            "role": "qubit_jj_port_support",
            "family": "qubit",
            "identifier": str(qubit_num),
            "qubit": int(qubit_num),
            "side": side,
            "positive_port_number": abs(int(port_number)),
            "polarity": "positive" if int(port_number) > 0 else "negative",
            "source_layer": "SEB1",
            "drawing_layer": self.PORT_SUPPORT_LAYER,
            "em_layer": self.PORT_SUPPORT_EM_LAYER,
            **geometry
        })
        self.awr_port_map["ports"].append({
            "name": port_name,
            "number": int(port_number),
            "role": f"qubit_jj_{side}",
            "family": "qubit",
            "identifier": str(qubit_num),
            "qubit": int(qubit_num),
            "side": side,
            "positive_port_number": abs(int(port_number)),
            "polarity": "positive" if int(port_number) > 0 else "negative",
            "patch_name": patch_name,
            "type": "edge",
            "port_type": "None",
            "layer": self.PORT_SUPPORT_EM_LAYER,
            "drawing_layer": self.PORT_SUPPORT_LAYER,
            "excitation_port": True,
            "relative_power_dbm": 0,
            "phase_deg": 0,
            "impedance_ohm": 50,
            "impedance_imag_ohm": 0,
            "deembed": True,
            "reference_plane_um": 0,
            "edge_segment_um": geometry["edge_segment_um"]
        })

    def _support_start_from_cross_section(self, cross_center, direction_deg, length_um, anchor):
        if anchor == "end":
            return self._rotated_stub_point(cross_center, direction_deg, -length_um, 0)
        if anchor == "start":
            return [float(cross_center[0]), float(cross_center[1])]
        if anchor == "center":
            return self._rotated_stub_point(cross_center, direction_deg, -length_um / 2, 0)
        raise ValueError(f"Unsupported port support anchor: {anchor}")

    def _reference_entries_for_cross_section(self, cross_center, direction_deg, reference_offset_um, orientation):
        negative_center = self._rotated_stub_point(cross_center, direction_deg, 0, -reference_offset_um)
        positive_center = self._rotated_stub_point(cross_center, direction_deg, 0, reference_offset_um)

        if orientation == "upper_lower":
            if negative_center[1] <= positive_center[1]:
                return [("lower_reference", -reference_offset_um), ("upper_reference", reference_offset_um)]
            return [("lower_reference", reference_offset_um), ("upper_reference", -reference_offset_um)]

        if orientation == "left_right":
            if negative_center[0] <= positive_center[0]:
                return [("left_reference", -reference_offset_um), ("right_reference", reference_offset_um)]
            return [("left_reference", reference_offset_um), ("right_reference", -reference_offset_um)]

        return [("negative_reference_a", -reference_offset_um), ("negative_reference_b", reference_offset_um)]

    def _add_port_support_patch(
            self,
            name,
            role,
            start,
            direction_deg,
            length_um,
            width_um,
            port_number,
            source_layer,
            edge_name="end",
            metadata=None):
        metadata = metadata or {}

        self.add(
            RoundRect(
                tuple(start),
                length_um,
                width_um,
                0,
                roundCorners=[0, 0, 0, 0],
                valign=const.MIDDLE,
                rotation=direction_deg,
                layer=self.PORT_SUPPORT_LAYER
            )
        )

        geometry = self._stub_support_geometry(
            start,
            direction_deg,
            length_um,
            width_um,
            edge_name=edge_name
        )

        patch_record = {
            "name": name,
            "role": role,
            "source_layer": source_layer,
            "drawing_layer": self.PORT_SUPPORT_LAYER,
            "em_layer": self.PORT_SUPPORT_EM_LAYER,
            **metadata,
            **geometry
        }
        self.awr_port_map["metal_patches"].append(patch_record)

        if port_number is not None:
            port_record = {
                "name": f"{name}_port",
                "number": int(port_number),
                "role": role,
                "patch_name": name,
                "type": "edge",
                "port_type": "None",
                "layer": self.PORT_SUPPORT_EM_LAYER,
                "drawing_layer": self.PORT_SUPPORT_LAYER,
                "excitation_port": True,
                "relative_power_dbm": 0,
                "phase_deg": 0,
                "impedance_ohm": 50,
                "impedance_imag_ohm": 0,
                "deembed": True,
                "reference_plane_um": 0,
                **metadata,
                "edge_segment_um": geometry["edge_segment_um"]
            }
            self.awr_port_map["ports"].append(port_record)

        return geometry

    def _add_cpw_cross_section_port_support(
            self,
            family,
            identifier,
            positive_port_number,
            cross_center,
            direction_deg,
            patch_size_um,
            reference_offset_um,
            source_layer,
            anchor="end",
            reference_orientation="left_right"):
        identifier_key = str(identifier).replace(" ", "_")
        edge_name = "start" if anchor == "start" else "end"
        center_start = self._support_start_from_cross_section(
            cross_center,
            direction_deg,
            patch_size_um,
            anchor
        )

        common_metadata = {
            "family": family,
            "identifier": str(identifier),
            "positive_port_number": int(positive_port_number),
            "cross_section_center_um": self._to_centered_gds_xy(cross_center),
            "direction_deg": self._round_um(direction_deg % 360),
            "patch_size_um": self._round_um(patch_size_um),
            "anchor": anchor
        }

        self._add_port_support_patch(
            name=f"{family}_{identifier_key}_center_support",
            role=f"{family}_center",
            start=center_start,
            direction_deg=direction_deg,
            length_um=patch_size_um,
            width_um=patch_size_um,
            port_number=positive_port_number,
            source_layer=source_layer,
            edge_name=edge_name,
            metadata={
                **common_metadata,
                "polarity": "positive"
            }
        )

        for reference_name, lateral_offset in self._reference_entries_for_cross_section(
                cross_center,
                direction_deg,
                reference_offset_um,
                reference_orientation):
            reference_start = self._rotated_stub_point(
                center_start,
                direction_deg,
                0,
                lateral_offset
            )
            self._add_port_support_patch(
                name=f"{family}_{identifier_key}_{reference_name}_support",
                role=f"{family}_{reference_name}",
                start=reference_start,
                direction_deg=direction_deg,
                length_um=patch_size_um,
                width_um=patch_size_um,
                port_number=-int(positive_port_number),
                source_layer=source_layer,
                edge_name=edge_name,
                metadata={
                    **common_metadata,
                    "polarity": "negative_reference",
                    "reference_for": int(positive_port_number),
                    "reference_position": reference_name
                }
            )
        
    ###Create all necessary launchpads for the chip. Returns a dictionary with the launchpad indices for the feedline and qubits.###
    # Input: NumberOfQubits - Desc: the number of qubits to create launchpads for. Must be an even number between 1 and 10. 
    #                       - Type: Int
    # Output: Desc: A dictionary with the launchpad indices for the feedline and qubits.                                                                                                
    #         - Type: Dict
    #         - Contents:   {
    #                       "feedline": feedline_launchpad_indices,
    #                       "qubits": qubit_launchpad_indices
    #                       }          
    def create_launchpads(self, NumberOfQubits):
        # The launchpad indices for the qubits. These indexes are based on the structure list in the parent class (Chip_LL_20port).
        # Note that the qubits are numbered from 1 to 10, but the structures are indexed from 0 to 19, and the numbering differs in handedness.
        wire_bond_rect = self.config['universal_properties']['wire_bond_rect']

        Lpadind = {
            "1":1,
            "2":0,
            "3":19,
            "4":18,
            "5":17,
            "6":16,
            "7":15,
            "8":14,
            "9":13,
            "10":12
        }
        #We have 3 constraints for the number of qubits: they have to be even, at least 1, and at most 10.
        if(NumberOfQubits>10):
            raise ValueError("This chip only supports up to 10 qubits. Please change the number of qubits to 10 or less.")
        if(NumberOfQubits<1):
            raise ValueError("This chip requires at least 1 qubit. Please change the number of qubits to 1 or more.")
        if(NumberOfQubits%2==1):
            raise ValueError("This chip requires an even number of qubits. Please change the number of qubits to an even number.")
        
        #Create the launchpads for the feedline

        if(self.config["feedline"]["using_purcell"] == True):
            s_fl_L = self.structures[6]
            s_fl_R = self.structures[7]
            CPW_launcher_MIT_LL(self, s_fl_L, w = self.defaults['w'], s = self.defaults['s'])
            CPW_launcher_MIT_LL(self, s_fl_R, w = self.defaults['w'], s = self.defaults['s'])
            feedline_launchpad_indeces = {"f_L":6,"f_R": 7}
        else:
            s_fl_L = self.structures[3]
            s_fl_R = self.structures[10]
            CPW_launcher_MIT_LL(self, s_fl_L, w = 10, s = self.defaults['s'])
            CPW_launcher_MIT_LL(self, s_fl_R, w = 10, s = self.defaults['s'])
            feedline_launchpad_indeces = {"f_L":3,"f_R": 10}

        if(wire_bond_rect):
            self._create_Launchpad_wireBondPad(s_fl_L)
            self._create_Launchpad_wireBondPad(s_fl_R)

        # Create the launchpads for the qubits. We start from the middle, ie, 5 and 6, and then go to the left and right.

        left_qubits = ['5', '4', '3', '2', '1']
        right_qubits = ['6', '7', '8', '9', '10']

        qubit_launchpad_indices = {}

        for qubit in range(0, int(NumberOfQubits/2)):
            # Create launch pads and add wire bond pads
            # Left side
            CPW_launcher_MIT_LL(self, self.structures[Lpadind[left_qubits[qubit]]])
            CPW_launcher_MIT_LL(self, self.structures[Lpadind[right_qubits[qubit]]])

            if (wire_bond_rect):
                self._create_Launchpad_wireBondPad(self.structures[Lpadind[left_qubits[qubit]]])
                self._create_Launchpad_wireBondPad(self.structures[Lpadind[right_qubits[qubit]]])

            qubit_launchpad_indices[left_qubits[qubit]] = Lpadind[left_qubits[qubit]]
            qubit_launchpad_indices[right_qubits[qubit]] = Lpadind[right_qubits[qubit]]

        #Return the launchpad indices
        return {
            "feedline": feedline_launchpad_indeces,
            "qubits": qubit_launchpad_indices
        }
    
    ### Create the Bus resonator for the chip, this is a resonator that couples to all qubits capacitively.
    # Input: TOL_LENGTH_X - Desc: The maximum length for the bus resonator. Given in um, if not specified, the default value from the config file is used.
    #        - Type: Int
    #        TOL_LENGTH_Y - Desc: The maximum height for the bus resonator. Given in um, if not specified, the default value from the config file is used.
    #        - Type: Int
    # Output: Desc: A dictionary with the top middle positions of the rectanglemon qubit and the resonator coupling pads
    #         - Type: Dict
    #         - Contents: { "1": {"qubit": [x, y], "resonator": [x, y]}, ..., "qubit/resonator index #": {"qubit": [x, y], "resonator: [x, y]" } }

    def create_feedline(self, in_launchpad, out_launchpad, feed_params):
        # Pull json values
        using_purcell = feed_params["using_purcell"]
        launchpad_dist = abs(in_launchpad.start[0] - out_launchpad.start[0]) # distance between the in and output launchpads
        #TODO raise value error if N_wiggles is not odd

        # make normal straight feedline if not using purcell
        if not using_purcell:
            feedline_start = list(in_launchpad.getPos())
            feedline_direction = in_launchpad.direction
            feedline_width = 10
            ## Note that the width of the feedline is set to 10 to match launchpad width.
            CPW_straight(self, in_launchpad, length=launchpad_dist, w=feedline_width, s=self.defaults['s'], layer=self.layer)
            self.feed_len = launchpad_dist
            feedline_end = list(in_launchpad.getPos())
            self._add_cpw_cross_section_port_support(
                family="feedline",
                identifier="left",
                positive_port_number=22,
                cross_center=feedline_start,
                direction_deg=feedline_direction,
                patch_size_um=feedline_width,
                reference_offset_um=feedline_width + self.defaults['s'],
                source_layer="BUSMAIN",
                anchor="start",
                reference_orientation="upper_lower"
            )
            self._add_cpw_cross_section_port_support(
                family="feedline",
                identifier="right",
                positive_port_number=23,
                cross_center=feedline_end,
                direction_deg=feedline_direction,
                patch_size_um=feedline_width,
                reference_offset_um=feedline_width + self.defaults['s'],
                source_layer="BUSMAIN",
                anchor="end",
                reference_orientation="upper_lower"
            )
            ## Now we add the number of airbridges specified in the config file to the middle of the feedline.
            feed_mid_pos = [out_launchpad.getPos()[0] - launchpad_dist/2+self.config['universal_properties']['airbridges_on_feedline']*70/2, in_launchpad.getPos()[1]]
            if self.config['universal_properties']['airbridges_on_feedline'] > 0:
                self.create_air_bridges(self.config["universal_properties"]['airbridges_on_feedline'], feed_mid_pos, -90, 70)
            return out_launchpad
        # Create purcell filter feedline
        if using_purcell:
            # Load params from JSON
            purcell_params = feed_params["purcell_params"]
            in_cap = feed_params['input_cap_params']
            out_cap = feed_params['output_cap_params']

            # Purcell total spanned width and height
            purcell_tot_width = purcell_params["span_width"] #um
            purcell_tot_height = purcell_params["span_height"] #um
            
            # Keep track of total feedline length
            in_cap_l = in_cap["taper_l"]*2 + in_cap["knuckle_l"]*2 + in_cap["prong_l"] + in_cap["prong_s"] 
            out_cap_l = out_cap["taper_l"]*2 + out_cap["knuckle_l"]*2 + out_cap["prong_l"] + out_cap["prong_s"]

            # Number of times wiggled to achieve desired total length
            N_wiggles = purcell_params["N_wiggles"]
            desired_tot_len = purcell_params["tot_length"]


            bend_rad_um = purcell_tot_height / (1+4*N_wiggles) # divide by # of bends that contribute to purcell filters total height
            bend_len_um = bend_rad_um * np.pi / 2 # arclength of each bend
            feedline_tot_len = 0
    
    
            CPW_bend(self, in_launchpad, angle=90, CCW=True, radius=bend_rad_um, w=self.CPW_WIDTH, s=self.defaults['s'], layer=self.layer)
            self._create_fork(in_launchpad, 
                                taper_l=in_cap["taper_l"], 
                                knuckle_l=in_cap["knuckle_l"], 
                                w0=self.CPW_WIDTH, 
                                w1=in_cap["fork_cap_w"],
                                s0=self.defaults['s'], 
                                s1=in_cap["taper_s1"], 
                                N=in_cap["N"],
                                prong_w=in_cap["prong_w"], 
                                prong_l=in_cap["prong_l"], 
                                prong_s=in_cap["prong_s"]
                                )
            

            # start measuring feedline length
            first_last_straight_len = (purcell_tot_width - bend_rad_um * 4 - launchpad_dist - (in_cap_l + out_cap_l)) / 2
            CPW_straight(self, in_launchpad, length=first_last_straight_len, w=self.CPW_WIDTH, s=self.defaults['s'], layer=self.layer)
            feedline_tot_len += first_last_straight_len

            if not N_wiggles == 1:
                added_length = (desired_tot_len / 2 - (bend_len_um*(1+2*N_wiggles) + first_last_straight_len + (purcell_tot_width - bend_rad_um*2)/2)) / (N_wiggles) #wiggle length extension
                print(desired_tot_len)
                print(bend_len_um*(1+2*N_wiggles),first_last_straight_len, (purcell_tot_width - bend_rad_um*2)/2)
                print(added_length)


            for i in range(N_wiggles):
                
                if i % 2:
                    CPW_bend(self, in_launchpad, angle=180, CCW=True, radius=bend_rad_um, w=self.CPW_WIDTH, s=self.defaults['s'], layer=self.layer)
                    feedline_tot_len += bend_len_um
                else:
                    CPW_bend(self, in_launchpad, angle=180, CCW=False, radius=bend_rad_um, w=self.CPW_WIDTH, s=self.defaults['s'], layer=self.layer)
                    feedline_tot_len += bend_len_um

                # if there is more than 1 wiggle, can extend middle to reach desired total length of purcell filter
                if N_wiggles > 1 and not i == N_wiggles - 1 and added_length > 0:
                    CPW_straight(self, in_launchpad, length=added_length, w=self.CPW_WIDTH, s=self.defaults['s'], layer=self.layer)
                    feedline_tot_len += added_length

            # Longest line across
            CPW_straight(self, in_launchpad, length=purcell_tot_width - bend_rad_um*2, w=self.CPW_WIDTH, s=self.defaults['s'], layer=self.layer)
            feedline_tot_len += purcell_tot_width - bend_rad_um*2

            ret = m.Structure.cloneAlong(in_launchpad, newDirection=-in_launchpad.direction)
            self.feed_len = purcell_tot_width - bend_rad_um*2 # store length of longest line across for attaching readout resonators

            # Bend back up
            for i in range(N_wiggles):
                if i % 2:
                    CPW_bend(self, in_launchpad, angle=180, CCW=True, radius=bend_rad_um, w=self.CPW_WIDTH, s=self.defaults['s'], layer=self.layer)
                    feedline_tot_len += bend_len_um
                else:
                    CPW_bend(self, in_launchpad, angle=180, CCW=False, radius=bend_rad_um, w=self.CPW_WIDTH, s=self.defaults['s'], layer=self.layer)
                    feedline_tot_len += bend_len_um

                # if there is more than 1 wiggle, can extend middle to reach desired total length of purcell filter
                if N_wiggles > 1 and not i == N_wiggles - 1 and added_length > 0:
                    CPW_straight(self, in_launchpad, length=added_length, w=self.CPW_WIDTH, s=self.defaults['s'], layer=self.layer)
                    feedline_tot_len += added_length
            
            CPW_straight(self, in_launchpad, length=first_last_straight_len, w=self.CPW_WIDTH, s=self.defaults['s'], layer=self.layer)
            feedline_tot_len += first_last_straight_len
            # stop measuring feedline length
            self._create_fork(in_launchpad, 
                                taper_l=out_cap["taper_l"], 
                                knuckle_l=out_cap["knuckle_l"], 
                                w0=self.CPW_WIDTH, 
                                w1=out_cap["fork_cap_w"],
                                s0=self.defaults['s'], 
                                s1=out_cap["taper_s1"], 
                                N=out_cap["N"],
                                prong_w=out_cap["prong_w"], 
                                prong_l=out_cap["prong_l"], 
                                prong_s=out_cap["prong_s"]
                                )

            CPW_bend(self, in_launchpad, angle=90, CCW=True, radius=bend_rad_um, w=self.CPW_WIDTH, s=self.defaults['s'], layer=self.layer)
            feedline_tot_len += bend_len_um

            # Sanity check - want this to be 7.5 currently
            print("Total feedline length: ", feedline_tot_len)

            return ret
    
    ### Create the Bus resonator for the chip, this is a resonator that couples to all qubits capacitively.
    # Input: TOL_LENGTH_X - Desc: The maximum length for the bus resonator. Given in um, if not specified, the default value from the config file is used.
    #        - Type: Int
    #        TOL_LENGTH_Y - Desc: The maximum height for the bus resonator. Given in um, if not specified, the default value from the config file is used.
    #        - Type: Int
    # Output: Desc: A dictionary with the top middle positions of the rectanglemon qubit and the resonator coupling pads
    #         - Type: Dict
    #         - Contents: { "1": {"qubit": [x, y], "resonator": [x, y]}, ..., "qubit/resonator index #": {"qubit": [x, y], "resonator: [x, y]" } }
    def create_bus_resonator(self, TOL_LENGTH_X=None, TOL_LENGTH_Y=None):
        # If the tolerances are not specified, use the defaults from the class
        if TOL_LENGTH_X is None:
            TOL_LENGTH_X = self.TOL_LENGTH_X
        if TOL_LENGTH_Y is None:
            TOL_LENGTH_Y = self.TOL_LENGTH_Y
        
        # Check if the tolerances are valid
        if TOL_LENGTH_X <= 0 or TOL_LENGTH_Y <= 0:
            raise ValueError("Tolerances must be positive values.")
        
        # Check if the tolerances are within the limits of the chip
        if TOL_LENGTH_X > self.width or TOL_LENGTH_Y > self.height:
            raise ValueError("Tolerances cannot be larger than the chip dimensions.")
        
        try:
            bus_resonator_params = self.config['bus_resonator']
            jr_width = bus_resonator_params['jellyfish_width']
            jr_height = bus_resonator_params['jellyfish_height']
            n_turns = bus_resonator_params['inductor_turns']
            cap_width = bus_resonator_params['capacitor_width']
            cap_gap = bus_resonator_params['capacitor_gap']
            cap_height = bus_resonator_params['teeth_height_with_gap']
            pl_gap = bus_resonator_params['plate_gap']
            edge_factor = bus_resonator_params['capacitor_edge_factor']
            jr_cap_width = bus_resonator_params['jellyfish_capacitor_width']
            jr_mod_cap_width = bus_resonator_params['jellyfish_bottom_half_capacitor_width_modifier']
            jr_top_hat = bus_resonator_params['jellyfish_top_hat']
            bus_top_center_support_extension = float(bus_resonator_params.get("port_support_bus_top_center_extension", 0))
            qubit_dist = bus_resonator_params['distance_to_qubits']
            res_dist = bus_resonator_params['distance_to_resonators']
            round_radius = bus_resonator_params['rounding_radius']
            moat_width = bus_resonator_params['moat_width']
            ind_CPW = bus_resonator_params['inductor_CPW_width']
            down_offset = bus_resonator_params['distance_from_middle']
            lateral_gap_reduction = bus_resonator_params['lateral_gap_reduction']
            teeth_gap = bus_resonator_params['teeth_capacitor_gap']
            teeth_width = bus_resonator_params['teeth_width']
            teeth_cap_heights = bus_resonator_params['teeth_capacitor_heights_with_gap']
            DRC_kink = bus_resonator_params['DRC_readout_kink']
         
        except KeyError as e:
            raise KeyError(f"Missing key in 'bus_resonator' section of JSON: {e}")
        
        # We'll use some qubit parameters to create a gap between the ground plane and qubit
        try:
            qubit_params = self.config["qubits"]
            qubit_cap_lengths = qubit_params["capacitor_lengths"]
            qubit_cap_gap = qubit_params["capacitor_gap"]
            qubit_widths = qubit_params["qubit_widths"]
            qubit_top_t_heights = qubit_params["top_t_heights"]
        except KeyError as e:
            raise KeyError(f"Missing key in 'qubits' section of JSON: {e}")
        
        # I want to grab the clearance from the squid loops to define the bottom of the qubit pad
        try:
            squid_params = self.config["squid_loops"]
            clearance = squid_params["loop_clearance"]
        except KeyError as e:
            raise KeyError(f"Missing key in 'squid_loops' section of JSON: {e}")
        
        # I want to grab the width and length of the hammer from the readout resonators to define a jacket that surround s the qubit with a capacitor gap
        try:
            readout_params = self.config["readout_resonators"]
            hammer_length = readout_params["hammer_length"]
            hammer_large_width = readout_params["hammer_large_width"]
        except KeyError as e:
            raise KeyError(f"Missing key in 'readout_resonators' section of JSON: {e}")


        self.structures.append(m.Structure(self, (self.width/2, self.height/2), direction=-90))
        
        #We're going to alter the cap gap for the qubit pads that we use
        lateral_cap_gap = qubit_cap_gap-lateral_gap_reduction
        
        
        # Adding capacitors for coupler resonator
        
        # Coordinate of the middle of the chip
        middle_coord = [self.width/2, self.height/2-down_offset]
        
        # Starting coordinate for bottom left edge of the jellyfish
        bottom_left_coord = [middle_coord[0] - jr_width/2, middle_coord[1] - jr_height/2]

        # Starting coordinate for bottom right edge of the jellyfish
        bottom_right_coord = [middle_coord[0] + jr_width/2, middle_coord[1] - jr_height/2]
        
        #Makes code more compact
        blc = bottom_left_coord
        brc = bottom_right_coord

        #Create a modified capacitor width for the bottom half of the jellyfish
        mod_jr_cap_width = jr_cap_width*jr_mod_cap_width
        bridge_length_for_ports = (TOL_LENGTH_X - (self.number_of_qubits-2)*cap_width - 2*cap_width/edge_factor - jr_width)/self.number_of_qubits
        if bridge_length_for_ports < 0:
            raise ValueError("The bridge length cannot be negative. Check the tolerances and capacitor dimensions.")

        ## Ground plane cutout for top half of bus resonator
        self.add(RoundRect((blc[0], blc[1]), jr_width, jr_height, layer="BUSMAIN", radius=round_radius/2, roundCorners=[1, 1, 0, 1]))

        # Create leftmost part of the jellyfish which is a mirror of the leftmost part
        ## Top left rectangle of jellyfish        
        self.add(RoundRect((blc[0]+cap_gap, blc[1]+jr_height/2), jr_cap_width, jr_height/2-cap_gap, layer="BUSRES", radius=round_radius/2, roundCorners=[1, 1, 0, 1]))
        ## Bottom left rectangle of jellyfish
        self.add(RoundRect((blc[0]+cap_gap+jr_cap_width, blc[1]+cap_gap), mod_jr_cap_width, jr_height/2-cap_gap, layer="BUSRES", radius=round_radius/2, roundCorners=[1, 1, 0, 1], hflip=True))
        ##DRC rectangle to cut off kink at first readout on left side
        self.add(RoundRect((middle_coord[0]-jr_width/2, middle_coord[0]+hammer_length+moat_width-down_offset), DRC_kink["x"], DRC_kink["y"], layer="BUSMAIN", radius=0, hflip=True))

        # Create rightmost part of the jellyfish which is a mirror of the leftmost part
        ## Top right rectangle of jellyfish  
        self.add(RoundRect((brc[0]-cap_gap, bottom_right_coord[1]+jr_height/2), cap_gap, jr_height/2-cap_gap, layer="BUSRES", radius=round_radius/2, roundCorners=[1, 1, 1, 0], hflip=True))
        ## Bottom right rectangle of jellyfish
        self.add(RoundRect((brc[0]-cap_gap-jr_cap_width, blc[1]+cap_gap), mod_jr_cap_width, jr_height/2-cap_gap, layer="BUSRES", radius=round_radius/2, roundCorners=[1, 1, 0, 1], hflip=False))
        #DRC rectangle to cut off kink at first readout on left side
        self.add(RoundRect((middle_coord[0]+jr_width/2, middle_coord[0]+hammer_length+moat_width-down_offset), DRC_kink["x"], DRC_kink["y"], layer="BUSMAIN", radius=0, hflip=False))

        #Now let's connect the two parts with straight lines and add inside curves to make the jellyfish shape
        # Top rectangle
        bus_top_left_x = blc[0]+cap_gap+jr_cap_width
        bus_top_y = blc[1]+jr_height-cap_gap
        bus_top_width = jr_width-2*(cap_gap+jr_cap_width)
        self.add(RoundRect((bus_top_left_x, bus_top_y), bus_top_width, jr_top_hat, layer="BUSRES", radius=round_radius/2, vflip=True))
        bus_top_center_y = bus_top_y - jr_top_hat / 2
        bus_support_size = jr_top_hat
        bus_center_start_x = bus_top_left_x
        bus_center_end_x = bus_center_start_x + bus_top_width
        readout_support_half_width = self.CPW_WIDTH / 2
        readout_reference_offset = self.CPW_WIDTH + self.CPW_GAP
        left_nearest_readout_center_x = middle_coord[0] - jr_width / 2 - bridge_length_for_ports / 2
        right_nearest_readout_center_x = middle_coord[0] + jr_width / 2 + bridge_length_for_ports / 2
        bus_left_conducting_edge_x = middle_coord[0] - jr_width / 2
        bus_right_conducting_edge_x = middle_coord[0] + jr_width / 2
        bus_left_readout_support_edge_x = (
            left_nearest_readout_center_x
            + readout_reference_offset
            + readout_support_half_width
        )
        bus_right_readout_support_edge_x = (
            right_nearest_readout_center_x
            - readout_reference_offset
            - readout_support_half_width
        )
        bus_left_support_length = bus_left_conducting_edge_x - bus_left_readout_support_edge_x
        bus_right_support_length = bus_right_readout_support_edge_x - bus_right_conducting_edge_x
        if bus_left_support_length <= 0 or bus_right_support_length <= 0:
            raise ValueError(
                "Bus side port support does not reach a positive length. "
                "Check the bus bridge, CPW, and readout support dimensions."
            )
        if bus_top_center_support_extension < 0:
            raise ValueError("port_support_bus_top_center_extension cannot be negative.")
        max_bus_top_center_support_extension = min(
            bus_center_start_x - bus_left_conducting_edge_x,
            bus_right_conducting_edge_x - bus_center_end_x
        )
        if bus_top_center_support_extension > max_bus_top_center_support_extension:
            raise ValueError(
                "port_support_bus_top_center_extension would overlap the bus "
                "reference supports. Reduce the extension or update the bus geometry."
            )
        bus_center_support_start_x = bus_center_start_x - bus_top_center_support_extension
        bus_center_support_length = bus_top_width + 2 * bus_top_center_support_extension
        bus_center_support_end_x = bus_center_support_start_x + bus_center_support_length
        bus_center_support_gap_to_reference = min(
            bus_center_support_start_x - bus_left_conducting_edge_x,
            bus_right_conducting_edge_x - bus_center_support_end_x
        )

        bus_patch_specs = [
            {
                "name": "bus_top_left_reference_support",
                "role": "bus_top_left_reference",
                "start_x": bus_left_readout_support_edge_x,
                "length_um": bus_left_support_length,
                "port_number": -21,
                "source_layer": "BUSMAIN",
                "identifier": "top_left_reference",
                "polarity": "negative_reference",
                "extra": {
                    "reference_for": 21,
                    "reference_position": "left_reference"
                }
            },
            {
                "name": "bus_top_center_support",
                "role": "bus_top_center",
                "start_x": bus_center_support_start_x,
                "length_um": bus_center_support_length,
                "port_number": 21,
                "source_layer": "BUSRES",
                "identifier": "top_center",
                "polarity": "positive",
                "extra": {
                    "support_extension_um": self._round_um(bus_top_center_support_extension),
                    "unextended_strip_length_um": self._round_um(bus_top_width)
                }
            },
            {
                "name": "bus_top_right_reference_support",
                "role": "bus_top_right_reference",
                "start_x": bus_right_conducting_edge_x,
                "length_um": bus_right_support_length,
                "port_number": -21,
                "source_layer": "BUSMAIN",
                "identifier": "top_right_reference",
                "polarity": "negative_reference",
                "extra": {
                    "reference_for": 21,
                    "reference_position": "right_reference"
                }
            }
        ]

        for spec in bus_patch_specs:
            self._add_port_support_patch(
                name=spec["name"],
                role=spec["role"],
                start=[spec["start_x"], bus_top_center_y],
                direction_deg=0,
                length_um=spec["length_um"],
                width_um=bus_support_size,
                port_number=spec["port_number"],
                source_layer=spec["source_layer"],
                edge_name="lower",
                metadata={
                    "family": "bus",
                    "identifier": spec["identifier"],
                    "positive_port_number": 21,
                    "polarity": spec["polarity"],
                    "placement": "top_line_discrete",
                    "source_layers": [spec["source_layer"]],
                    "cross_section_center_um": self._to_centered_gds_xy(
                        [middle_coord[0], bus_top_center_y]
                    ),
                    "edge_side": "resonator_facing",
                    "strip_length_um": self._round_um(spec["length_um"]),
                    "patch_size_um": self._round_um(bus_support_size),
                    "gap_to_signal_um": self._round_um(bus_center_support_gap_to_reference),
                    "readout_support_half_width_um": self._round_um(readout_support_half_width),
                    "readout_reference_offset_um": self._round_um(readout_reference_offset),
                    **spec["extra"]
                }
            )
      
        # Create the inductor
        inductor_width = jr_width - 4*cap_gap-2*jr_cap_width
        inductor_height = jr_height - 2*cap_gap - jr_top_hat
        
        ## FOR INDUCTOR CALCULATIONS:
        ## The inductor is placed at the center of the jellyfish, so we need to calculate its radius based on the number of turns and the height of the jellyfish.
        ## The radius is calculated as follows:
        ## inductor_radius = ((L)/2)/(2*n_turns+1) where L is the length of the inductor, which is the height of the jellyfish minus the capacitor gap and width
        inductor_radius = ((inductor_height-cap_gap)/2)/(2*n_turns+1)
        if (inductor_width < 0 or inductor_height < 0):
            raise ValueError("Inductor width or height cannot be negative. Check the capacitor dimensions and gaps.")
        
        
        inductor_coords = [middle_coord[0], middle_coord[1]+jr_height/2 - cap_gap-jr_top_hat]
        inductor = m.Structure(self, inductor_coords, direction=-90)
        self.structures.append(inductor)

        ### Width is a random number because I turned off pad_to_width. 
        Strip_straight(self, inductor, length=cap_gap, w = ind_CPW, layer="BUSRES")
        Strip_wiggles(self, inductor, w = ind_CPW,  radius = inductor_radius, pad_to_width=False,  
                        maxWidth= inductor_width/2, 
                         nTurns=n_turns,start_bend=True,CCW=False, layer="BUSRES")
        Strip_straight(self, inductor, length=cap_gap, w = ind_CPW, layer="BUSRES")
        
        # Mark the middle left and middle right gap of the jellyfish for qubit coupling pads
        middle_right = [middle_coord[0] + jr_width/2, middle_coord[1]]
        middle_left = [middle_coord[0] - jr_width/2 , middle_coord[1]]
        
        #Now let's define the middle bridge connecting the qubit coupling pads
        self.bridge_length = bridge_length_for_ports
        
        # We'll define this "moat length" to mean the distance between the coupling pad rectangles (ie, the metal etched away
        # to create the coupling pads) on the ground plane. 

        # List of qubits on the left side of the bus resonator (in order from right to left)
        left_qubits = ['5', '4', '3', '2', '1']
       
        # Dictionary to store the top middle positions of the qubit pads and bottom middle positions of resonator coupling pads
        qubit_resonator_positions = {}

       
        #Add ground plane bridge between the top half of the chip and the leftmost flank of the bus resonator
        flank_width = (self.number_of_qubits/2)*self.bridge_length+(self.number_of_qubits/2-1)*cap_width+cap_width/edge_factor
        self.add(RoundRect((middle_left[0], middle_left[1]+moat_width), flank_width, 2*moat_width+pl_gap, layer="BUSMAIN", radius=round_radius, roundCorners=[0, 0, 0, 0], hflip=True, vflip=True))
        self.add(RoundRect((middle_left[0]+cap_gap+jr_cap_width-mod_jr_cap_width, middle_left[1]), flank_width+cap_gap+jr_cap_width-mod_jr_cap_width, pl_gap, layer="BUSRES", radius=round_radius, roundCorners=[0, 0, 0, 0], hflip=True, vflip=True))

        # Add qubit pads on left side including the tiny patch at leftmost side
        # Add qubit pads on left side including the tiny patch at leftmost side
        ##Stores the position of the bottom left corner of the flanks
        leftmost = 0
        temp_cap_height = cap_height #We change the capacitor height to reduce bus g's, so here's a variable to keep track of any changes
        for i in range(int(self.number_of_qubits/2)):
            cap_height = temp_cap_height

            #Capacitor length for qubit
            qubit_cap_length = qubit_cap_lengths[left_qubits[i]]

            # Top t woidth for qubit
            top_t_height = qubit_top_t_heights[left_qubits[i]]

            #Qubit width
            qubit_width = qubit_widths[left_qubits[i]]

            bridge_coord_bottom = [middle_left[0]-i*(cap_width+self.bridge_length), middle_left[1]-moat_width-pl_gap]
            
            # Use the per-qubit teeth capacitor height from the JSON.
            cap_height = teeth_cap_heights[left_qubits[i]]
            
            # Store the top middle position of the qubit and bottom middle position of resonator pad

            pad_middle_pos = middle_left[0]-self.bridge_length/2 - i*(self.bridge_length+cap_width)
            resonator_position = [pad_middle_pos, middle_left[1]+res_dist+pl_gap]
            qubit_position = [pad_middle_pos, middle_left[1]-pl_gap-qubit_dist]
            qubit_resonator_positions[f"{left_qubits[i]}"] = {
                "qubit": np.round(qubit_position, 2),
                "resonator": np.round(resonator_position, 2)
            }
 
            # I'm going to impose that the capacitor width at the edges is going to be smaller than the rest of the capacitors for more space
            if i == self.number_of_qubits/2 - 1:
                cap_width = cap_width/edge_factor

            #Inside curves inner perimeter
            left_offset = self.bridge_length-lateral_cap_gap/2

            # up_offset = cap_height/2-cap_gap
           
            down_offset = cap_height-pl_gap-cap_gap-moat_width
            ## Inside curve bottom right
            self.add(InsideCurve((bridge_coord_bottom[0]-lateral_cap_gap/2-left_offset, bridge_coord_bottom[1]-down_offset), radius = round_radius, hflip= False, vflip=True, layer="BUSMAIN"))
            ## Inside curve bottom left
            self.add(InsideCurve((bridge_coord_bottom[0]-lateral_cap_gap/2-left_offset-cap_width, bridge_coord_bottom[1]-down_offset), radius = round_radius, hflip= True, vflip=True, layer="BUSMAIN"))
            
           
            ## Outside curve bottom right
            self.add(InsideCurve((bridge_coord_bottom[0]-lateral_cap_gap/2-left_offset, bridge_coord_bottom[1]-down_offset-cap_gap), radius = round_radius, hflip= False, vflip=False, layer="BUSMAIN"))
            ## Outside curve bottom left, noting that the leftmost should not have a curve
            if(i != self.number_of_qubits/2-1):
                self.add(InsideCurve((bridge_coord_bottom[0]-lateral_cap_gap/2-left_offset-cap_width, bridge_coord_bottom[1]-down_offset-cap_gap), radius = round_radius, hflip= True, vflip=False, layer="BUSMAIN"))
          
            #Check that the qubit cap_gap can fit into bus resonator including chip round radius
            if lateral_cap_gap < round_radius:
                raise ValueError("The qubit capacitor gap is too small or does not support the rounding radius. Please adjust the qubit capacitor gap or the rounding radius.")
            # Calculate the position of the bottom right rectangle 
            pad_x_bottom = bridge_coord_bottom[0]-self.bridge_length
            pad_y_bottom = bridge_coord_bottom[1]+moat_width
            br_pos = [pad_x_bottom, pad_y_bottom]

            #Create the jacket around the qubit coupling pad to ensure that the qubit is surrounded by a capacitor gap      
            thick_length = moat_width+qubit_dist+top_t_height+qubit_cap_gap 
            skinny_length = clearance+qubit_cap_length+qubit_dist - thick_length
            self.add(RoundRect(br_pos, self.bridge_length, thick_length, layer="BUSMAIN", radius=round_radius, roundCorners=[0, 1, 1, 0], vflip=True, hflip=False))
            self.add(RoundRect((br_pos[0]+self.bridge_length/2-qubit_width/2-qubit_cap_gap, br_pos[1]-thick_length), qubit_width+2*qubit_cap_gap, -skinny_length, radius = 0, layer="BUSMAIN", vflip=True, hflip=False))

            # # Calculate the position of bottom left rectangle, noting that leftmost rectangle has to be shorter since it doesn't flank a qubit
            pad_x_bottom_left = bridge_coord_bottom[0] - cap_width - self.bridge_length - lateral_cap_gap
            pad_y_bottom_left = bridge_coord_bottom[1]+moat_width
            leftmost = pad_x_bottom_left
            
            #Add teeth rectangles flanking qubit coupling pads
            ##Add right coupling pad
            pad_x_bottom_right = bridge_coord_bottom[0]
            pad_y_bottom_right = bridge_coord_bottom[1]+moat_width
            b_pos = [pad_x_bottom_right, pad_y_bottom_right]
            self.add(RoundRect((b_pos), teeth_width+2*teeth_gap, cap_height, layer="BUSMAIN", radius=round_radius, roundCorners=[1, 0, 0, 1], vflip=True, hflip=False))
            self.add(RoundRect(np.array(b_pos)+np.array([teeth_gap, 0]), teeth_width, cap_height-teeth_gap, layer="BUSRES", radius=round_radius, roundCorners=[1, 0, 0, 1], vflip=True, hflip=False))

            ##Add left coupling pad
            pad_x_bottom_right = bridge_coord_bottom[0]-self.bridge_length
            pad_y_bottom_right = bridge_coord_bottom[1]+moat_width
            b_pos = [pad_x_bottom_right, pad_y_bottom_right]
            self.add(RoundRect((b_pos), teeth_width+2*teeth_gap, cap_height, layer="BUSMAIN", radius=round_radius, roundCorners=[1, 0, 0, 1], vflip=True, hflip=True))
            self.add(RoundRect(np.array(b_pos)-np.array([teeth_gap, 0]), teeth_width, cap_height-teeth_gap, layer="BUSRES", radius=round_radius, roundCorners=[1, 0, 0, 1], vflip=True, hflip=True))

            # Returning the capacitor width to the original value for the next iteration
            if i == self.number_of_qubits/2 - 1:
                cap_width = cap_width*edge_factor
        
        
        # Now we patch the corner on the leftmost side of the bus resonator
        self.add(RoundRect((leftmost, middle_right[1]-pl_gap-moat_width), lateral_cap_gap, pl_gap+2*moat_width, layer="BUSMAIN", radius=round_radius))

        # List of qubits on the right side of the bus resonator (in order from left to right)
        right_qubits = ['6', '7', '8', '9', '10']
       
        #Make cap height the original value
        cap_height = temp_cap_height
        
        #Add ground plane bridge between the top half of the chip and the rightmost flank of the bus resonator
        flank_width = (self.number_of_qubits/2)*self.bridge_length+(self.number_of_qubits/2-1)*cap_width+cap_width/edge_factor
        self.add(RoundRect((middle_right[0], middle_right[1]+moat_width), flank_width, 2*moat_width+pl_gap, layer="BUSMAIN", radius=round_radius, roundCorners=[0, 0, 0, 0], hflip=False, vflip=True))
        self.add(RoundRect((middle_right[0]-(cap_gap+jr_cap_width-mod_jr_cap_width), middle_right[1]), flank_width+cap_gap+jr_cap_width-mod_jr_cap_width, pl_gap, layer="BUSRES", radius=round_radius, roundCorners=[0, 0, 0, 0], vflip=True))

        # Add qubit pads on right side including the tiny patch on the rightmost side
        temp_cap_height = cap_height
        rightmost = 0
        for i in range(int(self.number_of_qubits/2)):
            cap_height = temp_cap_height

            #Capacitor length for qubit
            qubit_cap_length = qubit_cap_lengths[right_qubits[i]]

            #Qubit width
            qubit_width = qubit_widths[right_qubits[i]]
            
            # Top t width for qubit
            top_t_height = qubit_top_t_heights[right_qubits[i]]
            
            #Define the bottom left coordinate of the bridge
            bridge_coord_bottom = [middle_right[0]+i*(cap_width+self.bridge_length), middle_right[1]-moat_width-pl_gap]
            
            # Use the per-qubit teeth capacitor height from the JSON.
            cap_height = teeth_cap_heights[right_qubits[i]]

            # Store the top middle position of the qubit and resonator pad
            pad_middle_pos = middle_right[0]+self.bridge_length/2 + i*(self.bridge_length+cap_width)
            resonator_position = [pad_middle_pos, middle_right[1]+res_dist+pl_gap]
            qubit_position = [pad_middle_pos, middle_right[1]-pl_gap-qubit_dist]
            qubit_resonator_positions[f"{right_qubits[i]}"] = {
                "qubit": np.round(qubit_position, 2),
                "resonator": np.round(resonator_position, 2)
            }

            # I'm going to impose that the capacitor width at the edges is going to be smaller than the rest of the capacitors for more space
            if i == self.number_of_qubits/2 - 1:
                cap_width = cap_width/edge_factor
            
            #Inside curves inner perimeter
            left_offset = self.bridge_length-cap_gap/2

            # up_offset = cap_height/2-cap_gap
            down_offset = cap_height-pl_gap-cap_gap-moat_width        
            pad_x_bottom = bridge_coord_bottom[0] + self.bridge_length 
            pad_y_bottom = bridge_coord_bottom[1] + moat_width
            br_pos = [pad_x_bottom, pad_y_bottom]

            #Create the jacket around the qubit coupling pad to ensure that the qubit is surrounded by a capacitor gap      
            thick_length = moat_width+qubit_dist+top_t_height+qubit_cap_gap 
            skinny_length = clearance+qubit_cap_length+qubit_dist - thick_length
            self.add(RoundRect(br_pos, self.bridge_length, thick_length, layer="BUSMAIN", radius=round_radius, roundCorners=[0, 1, 1, 0], vflip=True, hflip=True))
            self.add(RoundRect((br_pos[0]-self.bridge_length/2+qubit_width/2+qubit_cap_gap, br_pos[1]-thick_length), qubit_width+2*qubit_cap_gap, -skinny_length, radius = 0, layer="BUSMAIN", vflip=True, hflip=True))

            # Calculate the position  of bottom right rectangle, noting that the rightmost rectangle has to be shorter since there is no qubit there
            pad_x_bottom_left = bridge_coord_bottom[0] + cap_width + self.bridge_length
            pad_y_bottom_left = bridge_coord_bottom[1] + moat_width
            br_pos = [pad_x_bottom_left, pad_y_bottom_left]
            rightmost = pad_x_bottom_left

            # #Add bottom rectangle
            # pad_x_bottom = bridge_coord_bottom[0] 
            # pad_y_bottom = bridge_coord_bottom[1] - cap_height + moat_width + pl_gap
            # b_pos = [pad_x_bottom, pad_y_bottom]
            # self.add(dxf.rectangle((b_pos), -cap_width, teeth_gap, layer="BUSMAIN"))

             #Add teeth rectangles flanking qubit coupling pads
            ##Add left coupling pad
            pad_x_bottom_right = bridge_coord_bottom[0]
            pad_y_bottom_right = bridge_coord_bottom[1] + moat_width
            b_pos = [pad_x_bottom_right, pad_y_bottom_right]
            self.add(RoundRect((b_pos), teeth_width+2*teeth_gap, cap_height, layer="BUSMAIN", radius=round_radius, roundCorners=[1, 0, 0, 1], vflip=True, hflip=True))
            self.add(RoundRect(np.array(b_pos)-np.array([teeth_gap, 0]), teeth_width, cap_height-teeth_gap, layer="BUSRES", radius=round_radius, roundCorners=[1, 0, 0, 1], vflip=True, hflip=True))

            ##Add right coupling pad
            pad_x_bottom_right = bridge_coord_bottom[0]+self.bridge_length
            pad_y_bottom_right = bridge_coord_bottom[1]+moat_width
            b_pos = [pad_x_bottom_right, pad_y_bottom_right]
            self.add(RoundRect((b_pos), teeth_width+2*teeth_gap, cap_height, layer="BUSMAIN", radius=round_radius, roundCorners=[1, 0, 0, 1], vflip=True, hflip=False))
            self.add(RoundRect(np.array(b_pos)+np.array([teeth_gap, 0]), teeth_width, cap_height-teeth_gap, layer="BUSRES", radius=round_radius, roundCorners=[1, 0, 0, 1], vflip=True, hflip=False))


            # Returning the capacitor width to the original value for the next iteration
            if i == self.number_of_qubits/2 - 1:
                cap_width = cap_width*edge_factor
                
                
            
        # Now we patch the corner on the rightmost side of the bus resonator
        self.add(RoundRect((rightmost, middle_right[1]-pl_gap-moat_width), lateral_cap_gap, pl_gap+2*moat_width, layer="BUSMAIN", radius=round_radius))
        
        #return the qubit and resonator positions
        return qubit_resonator_positions
    
    ### Create a single rectanglemon qubit at a particular location on the chip
    # Input: qubit_structure 
    #               - Desc: A structure at the position of the qubit on the chip. Given as a list of [x, y] coordinates in um.
    #               - Type: Structure object from maskLib
    #         middle
    #               - Desc: Tells the code whether the qubit is closest to the bus resonator, ie, the two middle qubits. If 0, not middle.
    #                       If 1: middle left. If 2: middle right
    #               - Type: int
    # Output: Desc: the location of the bottom of the rectanglemon junction in [x, y] coordinates in um.
    #         - Type: List (float)
    def create_rectanglemon_qubit(self, qubit_structure, middle = 0):
        # Check if the qubit structure is a valid Structure object
        if not isinstance(qubit_structure, m.Structure):
            raise ValueError("Qubit position must be a list of [x, y] coordinates.")
        
        #Get all relevant parameters from the JSON file and make sure they are present
        try:
            qubit_params = self.config['qubits']
            cap_length = qubit_params['capacitor_length']
            cap_gap = qubit_params['capacitor_gap']
            qubit_width = qubit_params['qubit_width']
            r_ins = qubit_params['internal_rounding_radius']
            r_out = qubit_params['external_rounding_radius']
            bull_horn = qubit_params.get('bull_horn')  
        except KeyError as e:
            raise KeyError(f"Missing key in 'qubits' section of JSON: {e}")
        
        #I'm also going to grab some of the bus resonator parameters to add bull horns if specified
        try:
            bus_resonator_params = self.config['bus_resonator']
            bus_cap_height = bus_resonator_params['capacitor_height']
            bus_cap_gap = bus_resonator_params['capacitor_gap']
            pl_gap = bus_resonator_params['plate_gap']
            bus_round_radius = bus_resonator_params['rounding_radius']
            distance_to_qubits = bus_resonator_params['distance_to_qubits']
            jr_height = bus_resonator_params['jellyfish_height']
            moat_width = bus_resonator_params["moat_width"]
        except KeyError as e:
            raise KeyError(f"Missing key in 'bus_resonator' section of JSON: {e}")    

        # Middle position of the chip:
        middle_coord = [self.width/2, self.height/2]
        # Find the position of the qubit structure and create "Bull horns" if specified (Bull horns are just some inside curves that round off the gaps to the bus resonator)
        qubit_pos = list(qubit_structure.getPos())
        
        # Create the rectanglemon qubit at the qubit structure
        if bull_horn:
            qubit = Rectanglemon(self, qubit_structure, length = cap_length, 
                             width = self.moat_length-2*(20), s = 20,r_out = 0, r_ins=r_ins, layer=self.layer, defaults=self.defaults)
        else:
            qubit = Rectanglemon(self, qubit_structure, length = cap_length, r_top=r_out,
                             width = qubit_width, s = 20 ,r_out = r_out, r_ins=r_ins, layer=self.layer, defaults=self.defaults)

        # The two middle qubits, ie, the ones that flank the jellyfish, have a slight kink in their bottom corner closest to the resonator. 
        # We provide a solution with the middle functionality, noting that this kind is a "bull horn"
        if middle != 0:
            if bull_horn:
                if middle == 1:
                    self.add(InsideCurve((qubit_pos[0]+self.moat_length/2+(cap_gap-20), middle_coord[1]-jr_height/2), radius =bus_round_radius, hflip= True, vflip=True))  # Create the inside curve for the right bull horn
                    self.add(InsideCurve((qubit_pos[0]+self.moat_length/2+(cap_gap-20), middle_coord[1]-jr_height/2), radius =bus_round_radius, hflip= True, vflip=False))  # Create the inside curve for the right bull horn
                elif middle == 2:
                    self.add(InsideCurve((qubit_pos[0]-self.moat_length/2, middle_coord[1]-jr_height/2), radius = bus_round_radius, hflip= False, vflip=True))  # Create the inside curve for the left bull horn
                    self.add(InsideCurve((qubit_pos[0]-self.moat_length/2, middle_coord[1]-jr_height/2), radius = bus_round_radius, hflip= False, vflip=False)) # Create the inside curve for the left bull horn
                
                else:
                    raise ValueError("Middle needs to be 0, 1, or 2")
        return list(qubit_structure.getPos())  # Return the position of the bottom of the rectanglemon junction in [x, y] coordinates in um.

    ### Create a single Tmon qubit at a particular location on the chip
    # Input: qubit_structure
    #               - Desc: A structure at the position of the qubit on the chip. Given as a list of [x, y] coordinates in um.
    #               - Type: Structure object from maskLib
    #         middle
    #               - Desc: Tells the code whether the qubit is closest to the bus resonator, ie, the two middle qubits. If 0, not middle.
    #                       If 1: middle left. If 2: middle right
    #               - Type: int
    # Output: Desc: the location of the bottom of the rectanglemon junction in [x, y] coordinates in um.
    #         - Type: List (float)
    def create_Tmon_qubit(self, qubit_structure, qubitNum = 0):
        # Check if the qubit structure is a valid Structure object

        if not isinstance(qubit_structure, m.Structure):
            raise ValueError("Qubit position must be a list of [x, y] coordinates.")
        
        #Get all relevant parameters from the JSON file and make sure they are present
        try:
            qubit_params = self.config['qubits']
            cap_length = qubit_params['capacitor_lengths'][qubitNum]
            qubit_width = qubit_params['qubit_widths'][qubitNum]
            top_t_height = qubit_params['top_t_heights'][qubitNum]
            top_t_width = qubit_params['top_t_widths'][qubitNum]
        except KeyError as e:
            raise KeyError(f"Missing key in 'qubits' section of JSON: {e}")
        
        #I'm also going to grab some of the bus resonator parameters
        try:
            bus_resonator_params = self.config['bus_resonator']
            moat_width = bus_resonator_params["moat_width"]
            
        except KeyError as e:
            raise KeyError(f"Missing key in 'bus_resonator' section of JSON: {e}")  

        #And the Squid loop properties
        try:
            squid_loop_params = self.config['squid_loops']
            notch_width = squid_loop_params['notch_width']
            notch_length = squid_loop_params['notch_length']

        except KeyError as e:   
            raise KeyError(f"Missing key in 'squid_loop' section of JSON: {e}")
        
        
        # Create the Tmon qubit at the qubit structure (with the squid loop notch at the very bottom)
        qubit_structure.shiftPos(moat_width )
        Strip_straight(self, qubit_structure, length = top_t_height, w = top_t_width, layer="qubits", defaults=self.defaults)
        Strip_straight(self, qubit_structure, length = cap_length-top_t_height-notch_length, w = qubit_width, layer="qubits", defaults=self.defaults)
        CPW_straight(self, qubit_structure, length = notch_length, w = notch_width, s = (qubit_width - notch_width)/2, layer="qubits", defaults=self.defaults)
        return list(qubit_structure.getPos())  # Return the position of the bottom of the rectanglemon junction in [x, y] coordinates in um.
    
    ### Create the qubits for the chip. This function creates a rectanglemon qubit at each position specified in the bus resonator.
    # Input: None
    # Output: Desc: A dictionary with the qubit locations in [x, y] coordinates in um.
    #         - Type: Dict: {
    #                       "1": [x, y],
    #                       "2": [x, y],
    #                       ...
    #                       "qubit index #": [x, y]
    #                       }
    def create_qubits(self):

        # Make sure the bus resonator has been created before creating qubits
        if not hasattr(self, 'bus'):
            raise ValueError("Bus resonator must be created before creating qubits.")
        # We're going to import the qubit parameters from the JSON file for some checks of dimensions
        try:
            qubit_params = self.config['qubits']

            bull_horn = qubit_params.get('bull_horn')  
        except KeyError as e:
            raise KeyError(f"Missing key in 'qubits' section of JSON: {e}")

        #State that if bull_horn, qubit_width doesn't matter:
        if bull_horn:
            print("Bull horn qubit selected, capacitor width is not used, qubit will fit into bus resonator gap and edges will be rounded.")

        # Check if qubit fits in the moat length

       
        #Create a dictionary to store the location of the bottom of the rectanglemon junctions
        self.qubit_locations = {}

        #Iterate through the bus resonator dictionary to create qubits at the specified positions
        for qubitNum in self.bus:

            qubit_loc = self.bus[qubitNum]['qubit']
            qubit_structure = m.Structure(self, qubit_loc, direction=-90)
            self.structures.append(qubit_structure)
            # Create the rectanglemon qubit at the specified position, noting whether it is one of the two middle ones or not
            # Check if we are creating a Tmon or rectanglemon qubit
            if self.qubit_type == "Tmon":
                # if int(qubitNum) == self.number_of_qubits/2:
                #     junc_loc = self.create_Tmon_qubit(qubit_structure, middle=1)
                # elif int(qubitNum) == self.number_of_qubits/2+1:
                #     junc_loc = self.create_Tmon_qubit(qubit_structure, middle=2)
                # elif int(qubitNum) ==  self.number_of_qubits or int(qubitNum) == 1:
                #     junc_loc = self.create_Tmon_qubit(qubit_structure, middle=-1)
                # else:
                junc_loc = self.create_Tmon_qubit(qubit_structure, qubitNum = qubitNum)
                self.qubit_locations[qubitNum] = junc_loc
            elif self.qubit_type == "rectanglemon":
                if int(qubitNum) == self.number_of_qubits/2:
                    junc_loc = self.create_rectanglemon_qubit(qubit_structure, middle=1)
                elif int(qubitNum) == self.number_of_qubits/2+1:
                    junc_loc = self.create_rectanglemon_qubit(qubit_structure, middle=2)
                else:
                    junc_loc = self.create_rectanglemon_qubit(qubit_structure, middle=0)
                self.qubit_locations[qubitNum] = junc_loc
        # Return the qubit locations
        return self.qubit_locations
    
    ### Create the readout resonator for the chip. This function creates a readout resonator from the initial position to the final.
    # Input: init_position
    #               - Desc: The position of the readout resonator closest to the feedline in [x, y] coordinates in um.
    #               - Type: List (float)
    #         final_position
    #               - Desc: The final position of the readout resonator closest to the bus in [x, y] coordinates in um.
    #               - Type: List (float)
    #         radius
    #               - Desc: Radius of turns for the readout resonator -- changing this allows us to control the 
    #                 length of the resonator and thus its frequency
    #               - Type: float (um)
    # Output: Desc: readout resonator total length.
    #         - Type: float
    def create_readout_resonator(self, init_position, final_position, radius, angle, width, dir = 0, resonator_id=None):
        # Check if the initial and final positions are valid
        if not (isinstance(init_position, list) or isinstance(init_position, np.ndarray)) or not (isinstance(final_position, list) or isinstance(final_position, np.ndarray)):
            raise ValueError("Initial and final positions must be lists or numpy arrays of [x, y] coordinates.")
        if len(init_position) != 2 or len(final_position) != 2:
            raise ValueError("Initial and final positions must be lists of two elements [x, y].")
        
        # Get Bus resonator parameters from the JSON file
        try:
            bus_params = self.config['bus_resonator']
            moat_width = bus_params['moat_width']
        except KeyError as e:
            raise KeyError(f"Missing key in 'bus_resonator' section of JSON: {e}")
        # Get the readout resonator parameters from the JSON file
        try:
            readout_params = self.config['readout_resonators']
            # width = readout_params['inductive_coupling_width']
            nTurns = readout_params['number_of_turns']
            tap_len = readout_params['taper_length']
            ham_small_width = readout_params['hammer_small_width']
            ham_large_width = readout_params['hammer_large_width']
            ham_length = readout_params['hammer_length']
            init_length = readout_params['initial_length']
            hammer_gap = readout_params['hammer_gap']
            # n_wiggles = readout_params['number_of_airbridges_on_wiggles']
            # angle = readout_params['approach_angle']
        except KeyError as e:
            raise KeyError(f"Missing key in 'readout_resonators' section of JSON: {e}")

        # Create the readout resonator structure at the initial position
        readout_resonator = m.Structure(self, init_position, direction=dir)

        # Set the radius of any turns
        readout_resonator.defaults['radius'] = radius  
        
        #Setup a variable to calculate length for lambda/4 calculation
        total_length = 0

        #Set the turn direction as CCW
        if(dir == 0):
            CCW = True
        else:
            CCW = False

        # Add the first straight segment of the readout resonator that inductively couples to the feedline 
        CPW_straight(self, readout_resonator, width, s = self.CPW_GAP, w = self.CPW_WIDTH)
        CPW_bend(self, readout_resonator, CCW=CCW)
        self.create_air_bridges(2, readout_resonator.getPos(), 0, 140)  
        total_length += width + radius*np.pi/2

        CPW_straight(self,readout_resonator,init_length)
        CPW_bend(self,readout_resonator,CCW=CCW, angle=90)
        total_length += init_length + radius*np.pi/2

        #Add airbridges to areas with wiggles
        CCW_factor = 1 if CCW else -1
        current_pos = readout_resonator.getPos()
        n_wiggles = int((2 * radius)/85)+1
        self.create_air_bridges(int(n_wiggles/2), (current_pos[0] - CCW_factor*(radius-radius/n_wiggles), current_pos[1]) , 90*CCW_factor, 70)
        # for i in range(2*nTurns - 1):
        #     if(n_wiggles>1):
        #         self.create_air_bridges(n_wiggles, (current_pos[0] -CCW_factor*(radius-7.5), current_pos[1]-(i+1)*2*radius) , 90*CCW_factor, 70)
        #     # else:
        #     #     self.create_air_bridges(n_wiggles, (current_pos[0], current_pos[1]-(i+1)*2*radius) , 90*CCW_factor, 70)
        for i in range(nTurns):
            self.create_air_bridges(1, (current_pos[0] + 2*CCW_factor*(radius), current_pos[1]-(i+1)*4*radius+radius) , 0*CCW_factor, 70)
            self.create_air_bridges(1, (current_pos[0] - 2*CCW_factor*(radius), current_pos[1]-(i+1)*4*radius+3*radius) , 0*CCW_factor, 70)


        ## length means nothing in CPW_wiggles -- the parameter is just not used
        CPW_wiggles(self, readout_resonator, maxWidth=width, length=0,nTurns=nTurns, start_bend=False,CCW=CCW)

        total_length += 4*nTurns*radius-radius + (4*nTurns+1)*radius * np.pi/2

        # Calculate the x distance and y_distance and angle from the initial position to the final position and bend the CPW to get to the final position
        
        ## angle in radians to calculate the length
        angle_rad = np.radians(angle)
        ## Calculate the bend horizontal distance to subtract from the x distance
        bend_xdist = radius *(1- np.cos(angle_rad))

        #Check y distance to the final position again to make a straight segment over the bus
        x_distance = np.abs(final_position[0] - readout_resonator.getPos()[0]) - 2*bend_xdist
        y_distance = x_distance/(np.tan(np.radians(angle)))
        straight_distance = np.sqrt((x_distance)**2 + (y_distance)**2)

        #Bend the CPW in the direction of the final position and add airbridges
        CPW_bend(self,readout_resonator,CCW=not CCW, angle=angle)

        n = int(straight_distance/100)
        self.create_air_bridges(n, readout_resonator.getPos(), angle*(2*int(CCW)-1), 100)  

        #Add the bent straight segment to the readout resonator        
        CPW_straight(self, readout_resonator, straight_distance, w=self.CPW_WIDTH, s=self.CPW_GAP)

        # Calculate the angle to the final position again for alignment
        CPW_bend(self,readout_resonator,CCW=CCW, angle=angle)
        
        total_length += straight_distance + 2*radius*np.abs(angle_rad)

        #Final x and y distance check to make a fork to the bus resonator
        y_distance = readout_resonator.getPos()[1] - final_position[1] -ham_length- tap_len
        if y_distance < 0:
            raise ValueError("The readout resonator is longer than the bus resonator. Please adjust the parameters in the JSON file.")
        
        # section after wiggles
        n = int(y_distance/140)
        self.create_air_bridges(n, readout_resonator.getPos(), 0, 140)  
        CPW_straight(self,readout_resonator,length = y_distance)
        if resonator_id is not None:
            self._add_cpw_cross_section_port_support(
                family="readout",
                identifier=resonator_id,
                positive_port_number=10 + int(resonator_id),
                cross_center=list(readout_resonator.getPos()),
                direction_deg=readout_resonator.direction,
                patch_size_um=self.CPW_WIDTH,
                reference_offset_um=self.CPW_WIDTH + self.CPW_GAP,
                source_layer="BUSMAIN",
                anchor="end",
                reference_orientation="left_right"
            )
        # section coupled to qubit
        CPW_taper(self,readout_resonator,length=tap_len,w0=self.CPW_WIDTH,s0=5,w1=ham_small_width,s1=hammer_gap+(ham_large_width-ham_small_width)/2)
        CPW_straight(self, readout_resonator, 5, w=ham_large_width, s=hammer_gap) ### Ensure MIT LL compliance
        CPW_straight(self, readout_resonator, ham_length-5, w=ham_large_width, s=hammer_gap)
        CPW_stub_open(self,readout_resonator,length=0,r_out=0,r_ins=0,w=ham_large_width,s=moat_width)
        
        total_length += y_distance + tap_len + ham_length

        #Print lambda/4 of the readout resonator
        return total_length
        
    ### Create air bridges for the chip at a location.
    # Input: n
    #               - Desc: The number of air bridges to create.
    #               - Type: int
    #         loc   
    #               - Desc: The location of the air bridges in [x, y] coordinates in um.
    #               - Type: List (float)
    #         direction
    #               - Desc: The direction of the air bridges in degrees.
    #               - Type: float
    #         delta
    #               - Desc: The distance between the air bridges in um.
    #               - Type: float
    # Output: None
    #         - Type: None
    def create_air_bridges(self,n,loc,direction,delta = 70):
            start_x = loc[0]
            start_y = loc[1]
            direction = direction - 90
            delta_x = np.cos(np.radians(direction))*delta
            delta_y = np.sin(np.radians(direction))*delta
            for i in range(n):
                ab_struct = m.Structure(self,start = [start_x + i * delta_x, start_y + i*delta_y],direction=direction)
                Airbridge(self,ab_struct,lincolnLabs=True)


    ### Create all of the readout resonators with the first 5 from 
    # the left side of the feedline and the next 5 from the right side. Prints out resonator lengths
    # Inputs: bus
    #          - Desc: Locations of qubits and resonators 
    #          - Type: Dictionary
    #          - contents: { "1": {"qubit": [x, y], "resonator": [x, y]}, ..., "qubit/resonator index #": {"qubit": [x, y], "resonator: [x, y]" } }
    #         S_fl_R
    #          - Desc: Right launchpad of the feedline
    #          - Type: Structure
    #  Output: - Desc: Readut resonator lengths
    #          - Type: Dictionary
    #          - Contents: {"1": length of resonator 1 (float), "2": length of resonator 2 (float), ... , "{bus resonator readout position n}": length of resonator n (float)}
    ###

    def create_readout_resonators(self, bus, s_fl_R):

        # Initialize parameters from JSON file
        try:
            resonator_params = self.config["readout_resonators"]
            radii = resonator_params["radii"]
            spacing = resonator_params["spacing"]
            init_lengths = resonator_params["inductive_coupling_widths"]
            init_x_dist = resonator_params["distance_from_launchpad"]
            init_y_dist = resonator_params["distance_from_fluxlines"]
            angles = resonator_params["approach_angles"]
            widths = resonator_params["inductive_coupling_widths"]
        except KeyError as e:
            raise KeyError(f"Missing key in 'readout_resonators' section of JSON: {e}") 
        
        # Get the sum of the initial lengths of the readout resonators from the JSON file
        init_length = np.sum(list(init_lengths.values()))

        # Make sure that all of the resonators fit in the feedline

        ## Need to measure contribution from each radius since that's different for each readout resonator
        total_radii_length = 0
        for resonator in radii:
            total_radii_length+= radii[resonator]

        total_length = init_length+self.number_of_qubits*(spacing+self.CPW_WIDTH/2+self.CPW_GAP) +total_radii_length
        # if(total_length >= self.feed_len-2*init_x_dist):
        #     raise ValueError("The resonators don't fit across the feedline, readjust resonator parameters")
        
        # find initial positions of each resonator with respect to the feedline position
        leftmost = np.array(s_fl_R.getPos()) - np.array([self.feed_len-init_x_dist, init_y_dist])
        rightmost = np.array(s_fl_R.getPos()) - np.array([init_x_dist, init_y_dist])

        init_positions = []

        position_spacing = 0
        for i in range(int(self.number_of_qubits/2)):
            init_positions.append(leftmost + np.array([position_spacing, 0]))
            position_spacing += init_lengths[f"{int(i+1)}"]+spacing+self.CPW_WIDTH/2+self.CPW_GAP + radii[f"{i+1}"]

        position_spacing = 0
        for i in range(int(self.number_of_qubits/2)):
            init_positions.insert(int(self.number_of_qubits/2), rightmost - np.array([position_spacing, 0]))
            position_spacing += init_lengths[f"{int(self.number_of_qubits-i)}"]+spacing+self.CPW_WIDTH/2+self.CPW_GAP + radii[f"{int(self.number_of_qubits-i)}"]

        #Now we can create all of the readout resonators for each qubit position
        resonators = {}
        for bus_number, final_pos in bus.items():
            try:
                if(int(bus_number) < self.number_of_qubits/2+1):
                    resonator = self.create_readout_resonator(init_positions[int(bus_number)-1], final_pos["resonator"], radii[f"{bus_number}"], angles[f"{bus_number}"], widths[f"{bus_number}"], dir = 0, resonator_id=bus_number)
                else:
                    resonator = self.create_readout_resonator(init_positions[int(bus_number)-1], final_pos["resonator"], radii[f"{bus_number}"], angles[f"{bus_number}"], widths[f"{bus_number}"], dir = 180, resonator_id=bus_number)
            except:
                raise ValueError(f"Error on resonator {bus_number}")
            resonators[f"{bus_number}"] = resonator
        
        for i in range(self.number_of_qubits):
            print(f"Readout resonator {i+1} length: {resonators[f"{i+1}"]} um")

        return resonators
    ###
    # Create dc flux biasing lines based on json parameters. No inputs and outputs, intended to be private.
    # Requirements: bus resonator and qubits intiialized.
    def _create_fluxlines(self):
        ###-----------------------------------------------------------------------------
        #    ### main parameters.....
        try:
            flux_cfg = self.config["fluxlines"]
            R = flux_cfg.get("bending_radius", 100)
            T = flux_cfg["taper"]
            w, s = self.defaults["w"], self.defaults["s"]
            Q = flux_cfg["distance_qubit"]
            #parameters for end of fluxline
            bw1= flux_cfg["base_width_small"]
            bh1= flux_cfg["base_height_small"]
            bw2= flux_cfg["base_width_large"]
            bh2= flux_cfg["base_height_large"]
            ### PARAMETERS FOR END LOCATION
            qubit_params = self.config['qubits']
            squid_params = self.config['squid_loops']
        except KeyError as e:
            raise KeyError(f"Missing key in 'fluxlines' section of JSON: {e}")
        

        loc = self.bus['1']['qubit']
        end1 = [loc[0],loc[1]-qubit_params["capacitor_lengths"]["1"]-5-20-squid_params['extra_rect_length']]

        #fluxline 1
        start1 = self.structures[self.launchpads["qubits"]["1"]].start
        end1 = self.qubits["1"]
        loc = self.bus['1']['qubit']
        end1 = [loc[0],loc[1]-qubit_params["capacitor_lengths"]["1"]-5-20-squid_params['extra_rect_length']]
        dx1 = end1[0] - start1[0]
        dy1 = end1[1] - start1[1]

        flux1 = m.Structure(self, start1)
        self.structures.append(flux1)

        leg1 = 0.3 * dy1
        CPW_straight(self, flux1, length=-leg1, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)


        CPW_bend(self, angle=45, radius=R, structure=flux1, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)


        diag_angle = math.radians(45)
        diag_dx = dx1 * 0.45
        diag_len = diag_dx / math.cos(diag_angle)

        n = int(diag_len/70)+1
        self.create_air_bridges(n, flux1.getPos(), np.rad2deg(diag_angle), 70)
        CPW_straight(self, flux1, length=diag_len, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)


        CPW_bend(self, angle=45, radius=R, structure=flux1, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer, CCW=False)


        dx1_remain = end1[0] - flux1.getPos()[0] - R

        n = int(dx1_remain/70)+1
        self.create_air_bridges(n, flux1.getPos(), 90, 70)
        CPW_straight(self, flux1, length=dx1_remain, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)


        CPW_bend(self, angle=90, radius=R, structure=flux1, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer, CCW=False)


        dy1_final = end1[1] - flux1.getPos()[1] -Q
        CPW_straight(self, flux1, length=dy1_final, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)
        CPW_taper(self, flux1, length=T["length"], w0=self.defaults["w"], s0=self.defaults["s"], w1=T["w_final"], s1=T["s_final"], layer=self.layer)
        end_rec = flux1.getPos()
        angle_deg = flux1.direction
        angle_rad = math.radians(angle_deg)

        #Offset forward by e.g. 5 microns to place rectangle ahead of taper
        dx = 6 * math.cos(angle_rad)
        dy = 5 * math.sin(angle_rad)

        CPW_straight(self,flux1,length=bh1,w=T["w_final"],s=bw1,layer="BUSMAIN")

        #final two rectangles
        insert1_point_base_small = [flux1.getPos()[0]-T["w_final"]/2-T["s_final"],flux1.getPos()[1]]
        #in json this is base small
        
        self.add(dxf.rectangle(insert= insert1_point_base_small, width = bw1,  height = bh1, halign= "LEFT", valign="BOTTOM", rotation=0))
        insert1_point_base_large = [flux1.getPos()[0]-bw2/2,flux1.getPos()[1]+bh1]
        self.add(dxf.rectangle(insert= insert1_point_base_large, width = bw2,  height = bh2, halign= "MIDDLE", valign="BOTTOM",rotation=360))
        
        #CPW_taper(self, flux1, length=T["length"], w0=self.defaults["w"], s0=self.defaults["s"], w1=T["w_final"], s1=T["s_final"], layer=self.layer)
        #CPW_straight(self, flux1, length=5, w=T["w_final"], s=T["s_final"], layer=self.layer)

        ###fluxline 2   
        start2 = self.structures[self.launchpads["qubits"]["2"]].start
        end2 = self.qubits["2"]
        loc = self.bus['2']['qubit']
        end2 = [loc[0],loc[1]-qubit_params["capacitor_lengths"]["2"]-5-20-squid_params['extra_rect_length']]
        dx2 = end2[0] - start2[0]
        dy2 = end2[1] - start2[1]

        flux2 = m.Structure(self, start2)
        self.structures.append(flux2)

        dy2_frac = dy2 * 0.1
        CPW_straight(self, flux2, length=dy2_frac, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        CPW_bend(self, angle=45, radius=R, structure=flux2, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer,  CCW=False)

        dx2_diag = 0.8 * dx2
        diag2_len = dx2_diag / math.cos(math.radians(45))
        
        n = int(diag2_len/70)+1
        self.create_air_bridges(n, flux2.getPos(), 135, 70)
        
        CPW_straight(self, flux2, length=diag2_len, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)


        # Remaining horizontal distance to qubit
        dx2_remain = end2[0] - flux2.getPos()[0]
        dy2_remain = end2[1] - flux2.getPos()[1] - Q  # account for taper height if needed

        # The final 45° bend will add: R * (1 - sin(45)) in X and Y
        bend2_dx = R * (1 - math.cos(math.radians(45)))

        # So we subtract that from dx_remain to get second diagonal length
        dx2_diag2 = dx2_remain - bend2_dx
        diag22_len = dx2_diag2 / math.cos(math.radians(45))

        
        CPW_straight(self, flux2, length=diag22_len, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

       

        # Final bend
        CPW_bend(self, angle=45, radius=R, structure=flux2, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer, CCW=False)
        dy2_remain = end2[1] - flux2.getPos()[1] - Q
        CPW_straight(self, flux2, length=dy2_remain, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        CPW_taper(self, flux2, length=T["length"], w0=self.defaults["w"], s0=self.defaults["s"], w1=T["w_final"], s1=T["s_final"], layer=self.layer)
        end_rec = flux2.getPos()
        angle_deg = flux2.direction
        angle_rad = math.radians(angle_deg)

        #Offset forward by e.g. 5 microns to place rectangle ahead of taper
        dx = 6 * math.cos(angle_rad)
        dy = 5 * math.sin(angle_rad)

        CPW_straight(self,flux2,length=bh1,w=T["w_final"],s=bw1,layer="BUSMAIN")

        #final two rectangles
        insert2_point_base_small = [flux2.getPos()[0]-T["w_final"]/2-T["s_final"],flux2.getPos()[1]]
        #in json this is base small
        
        self.add(dxf.rectangle(insert= insert2_point_base_small, width = bw1,  height = bh1, halign= "LEFT", valign="BOTTOM", rotation=0))
        insert2_point_base_large = [flux2.getPos()[0]-bw2/2,flux2.getPos()[1]+bh1]
        self.add(dxf.rectangle(insert= insert2_point_base_large, width = bw2,  height = bh2, halign= "MIDDLE", valign="BOTTOM",rotation=360))
        
        #for fluxline 3
        start3 = self.structures[self.launchpads["qubits"]["3"]].start
        end3 = self.qubits["3"]
        loc = self.bus['3']['qubit']
        end3 = [loc[0],loc[1]-qubit_params["capacitor_lengths"]["3"]-5-20-squid_params['extra_rect_length']]
        dx3 = end3[0] - start3[0]
        dy3 = end3[1] - start3[1]
        flux3 = m.Structure(self, start3, direction = 90)
        self.structures.append(flux3)

        dx3_frac = dx3 * 0.1
        
        CPW_bend(self, angle=90, radius=R, structure=flux3, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)
        CPW_straight(self, flux3, length=dx3_frac, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)
        CPW_bend(self, angle=45, radius=R, structure=flux3, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer, CCW=False)
        dx3_diag = 0.7* dx3
        diag_len = dx3_diag / math.cos(math.radians(45))

        n = int(diag_len/70)+1
        self.create_air_bridges(n, flux3.getPos(), 135, 70)
        CPW_straight(self, flux3, length=diag_len, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        
        # Remaining horizontal distance to qubit
        dx3_remain = end3[0] - flux3.getPos()[0]
        
        # The final 45° bend will add: R * (1 - sin(45)) in X and Y
        bend3_dx = R * (1 - math.cos(math.radians(45)))

        # So we subtract that from dx_remain to get second diagonal length
        dx3_diag2 = dx3_remain - bend3_dx
        diag23_len = dx3_diag2 / math.cos(math.radians(45))
        CPW_straight(self, flux3, length=diag23_len, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        # Final bend

        CPW_bend(self, angle=45, radius=R, structure=flux3, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer, CCW=False)
        dy3_remain = end3[1] - flux3.getPos()[1] - Q

        n = int(dy3_remain/70)
        self.create_air_bridges(n, flux3.getPos(), 180, 70)
        CPW_straight(self, flux3, length=dy3_remain, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        CPW_taper(self, flux3, length=T["length"], w0=self.defaults["w"], s0=self.defaults["s"], w1=T["w_final"], s1=T["s_final"], layer=self.layer)
        end_rec = flux3.getPos()
        angle_deg = flux3.direction
        angle_rad = math.radians(angle_deg)

        CPW_straight(self,flux3,length=bh1,w=T["w_final"],s=bw1,layer="BUSMAIN")

        #Offset forward by e.g. 5 microns to place rectangle ahead of taper
        dx = 6 * math.cos(angle_rad)
        dy = 5 * math.sin(angle_rad)

        #final two rectangles
        insert3_point_base_small = [flux3.getPos()[0]-T["w_final"]/2-T["s_final"],flux3.getPos()[1]]
        #in json this is base small
        
        self.add(dxf.rectangle(insert= insert3_point_base_small, width = bw1,  height = bh1, halign= "LEFT", valign="BOTTOM", rotation=0))
        insert3_point_base_large = [flux3.getPos()[0]-bw2/2,flux3.getPos()[1]+bh1]
        self.add(dxf.rectangle(insert= insert3_point_base_large, width = bw2,  height = bh2, halign= "MIDDLE", valign="BOTTOM",rotation=360))
        

         ###fluxline 4  
        start4 = self.structures[self.launchpads["qubits"]["4"]].start
        end4 = self.qubits["4"]
        loc = self.bus['4']['qubit']
        end4 = [loc[0],loc[1]-qubit_params["capacitor_lengths"]["4"]-5-20-squid_params['extra_rect_length']]
        dx4 = end4[0] - start4[0]
        dy4 = end4[1] - start4[1]
        flux4 = m.Structure(self, start4, direction=90)
        self.structures.append(flux4)
        
        #dx4_frac = dx4 * 0.05
        
        CPW_bend(self, angle=45, radius=R, structure=flux4, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)
        #CPW_straight(self, flux4, length=dx4_frac, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)
        # CPW_bend(self, angle=45, radius=R, structure=flux4, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer, CCW=False)
        dx4_diag = 0.85* dx4
        diag4_len = dx4_diag / math.cos(math.radians(45))

        n = int(diag4_len/70)+1
        self.create_air_bridges(n, flux4.getPos(), 135, 70)

        CPW_straight(self, flux4, length=diag4_len, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        #CPW_bend(self, angle=45, radius=R, structure=flux4, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        dx4_remaining = end4[0] - flux4.getPos()[0]
        bend4_dx = R * (1 - math.cos(math.radians(45)))

        # So we subtract that from dx_remain to get second diagonal length
        dx4_diag2 = dx4_remaining - bend4_dx
        diag24_len = dx4_diag2 / math.cos(math.radians(45))
        CPW_straight(self, flux4, length=diag24_len, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        CPW_bend(self, angle=45, radius=R, structure=flux4, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer, CCW=False)

        dy4_final = end4[1] - flux4.getPos()[1]  -Q

        n = int(dy4_final/70)
        self.create_air_bridges(n, flux4.getPos(), 180, 70)

        CPW_straight(self, flux4, length=dy4_final, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        CPW_taper(self, flux4, length=T["length"], w0=self.defaults["w"], s0=self.defaults["s"], w1=T["w_final"], s1=T["s_final"], layer=self.layer)
        end_rec = flux4.getPos()
        angle_deg = flux4.direction
        angle_rad = math.radians(angle_deg)

        CPW_straight(self,flux4,length=bh1,w=T["w_final"],s=bw1,layer="BUSMAIN")

        #Offset forward by e.g. 5 microns to place rectangle ahead of taper
        dx = 6 * math.cos(angle_rad)
        dy = 5 * math.sin(angle_rad)

        #final two rectangles
        insert4_point_base_small = [flux4.getPos()[0]-T["w_final"]/2-T["s_final"],flux4.getPos()[1]]
        #in json this is base small
        
        self.add(dxf.rectangle(insert= insert4_point_base_small, width = bw1,  height = bh1, halign= "LEFT", valign="BOTTOM", rotation=0))
        insert4_point_base_large = [flux4.getPos()[0]-bw2/2,flux4.getPos()[1]+bh1]
        self.add(dxf.rectangle(insert= insert4_point_base_large, width = bw2,  height = bh2, halign= "MIDDLE", valign="BOTTOM",rotation=360))
        
        #fluxline 5
        start5 = self.structures[self.launchpads["qubits"]["5"]].start
        end5 = self.qubits["5"]
        loc = self.bus['5']['qubit']
        end5 = [loc[0],loc[1]-qubit_params["capacitor_lengths"]["5"]-5-20-squid_params['extra_rect_length']]
        dx5 = end5[0] - start5[0]
        dy5 = end4[1] - start5[1]
        flux5 = m.Structure(self, start5, direction=90)
        self.structures.append(flux5)
        CPW_straight(self, flux5, length = dy4/12, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)  
        CPW_bend(self, angle=90, radius = dx5/2, structure=flux5, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)
        dx_remaining5 = end5[0] - flux5.getPos()[0]-R/2
        # CPW_straight(self, flux5, length = dx_remaining5 , w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)  
        CPW_bend(self, angle=90, radius =dx5/2, structure=flux5, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer, CCW=False)
        dy_remaining5 = end5[1]- flux5.getPos()[1]  -Q

        n = int(dy_remaining5/70)
        self.create_air_bridges(n, flux5.getPos(), 180, 70)
        
        CPW_straight(self, flux5, length = dy_remaining5, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)
        
        CPW_taper(self, flux5, length=T["length"], w0=self.defaults["w"], s0=self.defaults["s"], w1=T["w_final"], s1=T["s_final"], layer=self.layer)
        end_rec = flux5.getPos()
        angle_deg = flux5.direction
        angle_rad = math.radians(angle_deg)

        CPW_straight(self,flux5,length=bh1,w=T["w_final"],s=bw1,layer="BUSMAIN")

        #Offset forward by e.g. 5 microns to place rectangle ahead of taper
        dx = 6 * math.cos(angle_rad)
        dy = 5 * math.sin(angle_rad)

        #final two rectangles
        insert5_point_base_small = [flux5.getPos()[0]-T["w_final"]/2-T["s_final"],flux5.getPos()[1]]
        #in json this is base small
        
        self.add(dxf.rectangle(insert= insert5_point_base_small, width = bw1,  height = bh1, halign= "LEFT", valign="BOTTOM", rotation=0))
        insert5_point_base_large = [flux5.getPos()[0]-bw2/2,flux5.getPos()[1]+bh1]
        self.add(dxf.rectangle(insert= insert5_point_base_large, width = bw2,  height = bh2, halign= "MIDDLE", valign="BOTTOM",rotation=360))
        

        #fluxline 6 
        start6 = self.structures[self.launchpads["qubits"]["6"]].start
        end6 = self.qubits["6"]
        loc = self.bus['6']['qubit']
        end6 = [loc[0],loc[1]-qubit_params["capacitor_lengths"]["6"]-5-20-squid_params['extra_rect_length']]
        dx6 = end6[0] - start6[0]
        dy6 = end6[1] - start6[1]
        flux6 = m.Structure(self, start6, direction=90)
        self.structures.append(flux6)
        CPW_straight(self, flux6, length = dy4/12, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)  
        CPW_bend(self, angle=90, radius =np.abs(dx6)/2, structure=flux6, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer,CCW=False)
        dx_remaining6 = flux6.getPos()[0]- end6[0] -R/2
        # CPW_straight(self, flux6, length = dx_remaining6, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)  
        CPW_bend(self, angle=90, radius =np.abs(dx6)/2, structure=flux6, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)
        dy_remaining6 = end6[1]- flux6.getPos()[1]  -Q
        #CPW_bend(self, angle=90, radius =R, structure=flux6, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer, CCW=False)
        
        n = int(dy_remaining6/70)
        self.create_air_bridges(n, flux6.getPos(), 180, 70)
        
        CPW_straight(self, flux6, length = dy_remaining6, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)
        #end bit
        CPW_taper(self, flux6, length=T["length"], w0=self.defaults["w"], s0=self.defaults["s"], w1=T["w_final"], s1=T["s_final"], layer=self.layer)
        end_rec = flux6.getPos()
        angle_deg = flux6.direction
        angle_rad = math.radians(angle_deg)

        CPW_straight(self,flux6,length=bh1,w=T["w_final"],s=bw1,layer="BUSMAIN")

        #Offset forward by  5 microns to place rectangle ahead of taper
        dx = 6 * math.cos(angle_rad)
        dy = 5 * math.sin(angle_rad)

        #final two rectangles
        insert6_point_base_small = [flux6.getPos()[0]-T["w_final"]/2-T["s_final"],flux6.getPos()[1]]
        #in json this is base small
        
        self.add(dxf.rectangle(insert= insert6_point_base_small, width = bw1,  height = bh1, halign= "LEFT", valign="BOTTOM", rotation=0))
        insert6_point_base_large = [flux6.getPos()[0]-bw2/2,flux6.getPos()[1]+bh1]
        self.add(dxf.rectangle(insert= insert6_point_base_large, width = bw2,  height = bh2, halign= "MIDDLE", valign="BOTTOM",rotation=360))
        
        #fluxline 7 
        start7 = self.structures[self.launchpads["qubits"]["7"]].start
        end7 = self.qubits["7"]
        loc = self.bus['7']['qubit']
        end7 = [loc[0],loc[1]-qubit_params["capacitor_lengths"]["7"]-5-20-squid_params['extra_rect_length']]
        dx7 = end7[0] - start7[0]
        dy7 = end7[1] - start7[1]
        flux7 = m.Structure(self, start7, direction=90)
        self.structures.append(flux7)
        #----------
        CPW_bend(self, angle=45, radius=R, structure=flux7, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer, CCW=False)
        #CPW_straight(self, flux4, length=dx4_frac, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)
        # CPW_bend(self, angle=45, radius=R, structure=flux4, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer, CCW=False)
        dx7_diag = 0.85* dx7
        diag7_len = dx7_diag / math.cos(math.radians(45))
        
        
        n = int(-diag7_len/70)+1
        self.create_air_bridges(n, flux7.getPos(), -135, 70)

        CPW_straight(self, flux7, length=-diag7_len, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        #CPW_bend(self, angle=45, radius=R, structure=flux4, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        dx7_remaining = end7[0] - flux7.getPos()[0]
        bend7_dx = R * (1 - math.cos(math.radians(45)))

        # So we subtract that from dx_remain to get second diagonal length
        dx7_diag2 = dx7_remaining + bend7_dx
        diag27_len = dx7_diag2 / math.cos(math.radians(45))

        
        n = int(diag7_len/70)
        self.create_air_bridges(n, flux7.getPos(), 45, 70)
        CPW_straight(self, flux7, length=-diag27_len, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        CPW_bend(self, angle=45, radius=R, structure=flux7, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer, CCW=True)
        dy7_final = end7[1] - flux7.getPos()[1]  -Q


        n = int(dy7_final/70)
        self.create_air_bridges(n, flux7.getPos(), 180, 70)
        
        CPW_straight(self, flux7, length=dy7_final, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        CPW_taper(self, flux7, length=T["length"], w0=self.defaults["w"], s0=self.defaults["s"], w1=T["w_final"], s1=T["s_final"], layer=self.layer)
        end_rec = flux7.getPos()
        angle_deg = flux7.direction
        angle_rad = math.radians(angle_deg)

        CPW_straight(self,flux7,length=bh1,w=T["w_final"],s=bw1,layer="BUSMAIN")

        #Offset forward by e.g. 5 microns to place rectangle ahead of taper
        dx = 6 * math.cos(angle_rad)
        dy = 5 * math.sin(angle_rad)

        #final two rectangles
        insert7_point_base_small = [flux7.getPos()[0]-T["w_final"]/2-T["s_final"],flux7.getPos()[1]]
        #in json this is base small
        
        self.add(dxf.rectangle(insert= insert7_point_base_small, width = bw1,  height = bh1, halign= "LEFT", valign="BOTTOM", rotation=0))
        insert7_point_base_large = [flux7.getPos()[0]-bw2/2,flux7.getPos()[1]+bh1]
        self.add(dxf.rectangle(insert= insert7_point_base_large, width = bw2,  height = bh2, halign= "MIDDLE", valign="BOTTOM",rotation=360))
        
        
        ###fluxline 8 
        start8 = self.structures[self.launchpads["qubits"]["8"]].start
        end8 = self.qubits["8"]
        loc = self.bus['8']['qubit']
        end8 = [loc[0],loc[1]-qubit_params["capacitor_lengths"]["8"]-5-20-squid_params['extra_rect_length']]
        dx8 = end8[0] - start8[0]
        dy8 = end8[1] - start8[1]
        flux8 = m.Structure(self, start8, direction = 90)
        self.structures.append(flux8)

        dx8_frac = dx8 * 0.1
        
        CPW_bend(self, angle=90, radius=R, structure=flux8, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer, CCW=False)
        CPW_straight(self, flux8, length=-dx8_frac, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)
        CPW_bend(self, angle=45, radius=R, structure=flux8, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)
        dx8_diag = 0.7* dx8
        diag8_len = dx8_diag / math.cos(math.radians(45))

        n = int(-diag8_len/70)+1
        self.create_air_bridges(n, flux8.getPos(), -135, 70)

        CPW_straight(self, flux8, length=-diag8_len, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        
        # Remaining horizontal distance to qubit
        dx8_remain = end8[0] - flux8.getPos()[0]
        
        # The final 45° bend will add: R * (1 - sin(45)) in X and Y
        bend8_dx = R * (1 - math.cos(math.radians(45)))

        # So we subtract that from dx_remain to get second diagonal length
        dx8_diag2 = dx8_remain + bend8_dx
        diag28_len = dx8_diag2 / math.cos(math.radians(45))
        CPW_straight(self, flux8, length=-diag28_len, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        # Final bend

        CPW_bend(self, angle=45, radius=R, structure=flux8, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer, CCW=True)
        dy8_remain = end8[1] - flux8.getPos()[1] - Q
        
        n = int(dy8_remain/70)
        self.create_air_bridges(n, flux8.getPos(), 180, 70)
        
        CPW_straight(self, flux8, length=dy8_remain, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        CPW_taper(self, flux8, length=T["length"], w0=self.defaults["w"], s0=self.defaults["s"], w1=T["w_final"], s1=T["s_final"], layer=self.layer)
        end_rec = flux8.getPos()
        angle_deg = flux8.direction
        angle_rad = math.radians(angle_deg)

        CPW_straight(self,flux8,length=bh1,w=T["w_final"],s=bw1,layer="BUSMAIN")

        #Offset forward by e.g. 5 microns to place rectangle ahead of taper
        dx = 6 * math.cos(angle_rad)
        dy = 5 * math.sin(angle_rad)

        #final two rectangles
        insert8_point_base_small = [flux8.getPos()[0]-T["w_final"]/2-T["s_final"],flux8.getPos()[1]]
        #in json this is base small
        
        self.add(dxf.rectangle(insert= insert8_point_base_small, width = bw1,  height = bh1, halign= "LEFT", valign="BOTTOM", rotation=0))
        insert8_point_base_large = [flux8.getPos()[0]-bw2/2,flux8.getPos()[1]+bh1]
        self.add(dxf.rectangle(insert= insert8_point_base_large, width = bw2,  height = bh2, halign= "MIDDLE", valign="BOTTOM",rotation=360))
        
        ###fluxline 9
        start9 = self.structures[self.launchpads["qubits"]["9"]].start
        end9 = self.qubits["9"]
        loc = self.bus['9']['qubit']
        end9 = [loc[0],loc[1]-qubit_params["capacitor_lengths"]["9"]-5-20-squid_params['extra_rect_length']]
        dx9 = end9[0] - start9[0]
        dy9 = end9[1] - start9[1]

        flux9 = m.Structure(self, start9, direction = 180)
        self.structures.append(flux9)

        #Remaining horizontal distance to qubit
        dx2_remain = end2[0] - flux2.getPos()[0]
        dy2_remain = end2[1] - flux2.getPos()[1] - Q  # account for taper height if needed

        #The final 45 bend will add R * (1 - sin(45)) in X and Y
        bend2_dx = R * (1 - math.cos(math.radians(45)))

        #we subtract that from dx_remain to get second diagonal length
        dx2_diag2 = dx2_remain - bend2_dx
        diag22_len = dx2_diag2 / math.cos(math.radians(45))
        
        dy9_frac = dy9 * 0.1
        CPW_straight(self, flux9, length= dy9_frac, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        CPW_bend(self, angle=45, radius=R, structure=flux9, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        dx9_diag = 0.8 * dx9
        diag9_len = dx9_diag / math.cos(math.radians(45))

        n = int(-diag9_len/70)
        self.create_air_bridges(n, flux9.getPos(), -135, 70)

        CPW_straight(self, flux9, length=-diag9_len, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        
        dx9_remain = end9[0] - flux9.getPos()[0]
        dy9_remain = end9[1] - flux9.getPos()[1] - Q  # account for taper height if needed

        # The final 45° bend will add: R * (1 - sin(45)) in X and Y
        bend9_dx = R * (1 - math.cos(math.radians(45)))

        # So we subtract that from dx_remain to get second diagonal length
        dx9_diag2 = dx9_remain +bend9_dx
        diag29_len = dx9_diag2 / math.cos(math.radians(45))
        CPW_straight(self, flux9, length=-diag29_len, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        # Final bend
        CPW_bend(self, angle=45, radius=R, structure=flux9, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer, CCW=True)
        dy9_remain = end9[1] - flux9.getPos()[1] - Q
        CPW_straight(self, flux9, length=dy9_remain, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        CPW_taper(self, flux9, length=T["length"], w0=self.defaults["w"], s0=self.defaults["s"], w1=T["w_final"], s1=T["s_final"], layer=self.layer)
        end_rec = flux9.getPos()
        angle_deg = flux9.direction
        angle_rad = math.radians(angle_deg)

        CPW_straight(self,flux9,length=bh1,w=T["w_final"],s=bw1,layer="BUSMAIN")

        #Offset forward by e.g. 5 microns to place rectangle ahead of taper
        dx = 6 * math.cos(angle_rad)
        dy = 5 * math.sin(angle_rad)

        #final two rectangles
        insert9_point_base_small = [flux9.getPos()[0]-T["w_final"]/2-T["s_final"],flux9.getPos()[1]]
        #in json this is base small
        
        self.add(dxf.rectangle(insert= insert9_point_base_small, width = bw1,  height = bh1, halign= "LEFT", valign="BOTTOM", rotation=0))
        insert9_point_base_large = [flux9.getPos()[0]-bw2/2,flux9.getPos()[1]+bh1]
        self.add(dxf.rectangle(insert= insert9_point_base_large, width = bw2,  height = bh2, halign= "MIDDLE", valign="BOTTOM",rotation=360))
        
        ###fluxline 10
        start10 = self.structures[self.launchpads["qubits"]["10"]].start
        end10 = self.qubits["10"]
        loc = self.bus['10']['qubit']
        end10 = [loc[0],loc[1]-qubit_params["capacitor_lengths"]["10"]-5-20-squid_params['extra_rect_length']]
        dx10 = end10[0] - start10[0]
        dy10 = end10[1] - start10[1]

        flux10 = m.Structure(self, start10, direction=180 )
        self.structures.append(flux10)

        leg10 = 0.45 * dy10
        CPW_straight(self, flux10, length=-leg10, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        CPW_bend(self, angle=45, radius=R, structure=flux10, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer,  CCW=False)

        diag_angle = math.radians(45)
        diag10_dx = dx10 * 0.43
        diag10_len = diag10_dx / math.cos(diag_angle)

        n = int(-diag10_len/70)+1
        self.create_air_bridges(n, flux10.getPos(), -45, 70)

        CPW_straight(self, flux10, length=-diag10_len, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        CPW_bend(self, angle=45, radius=R, structure=flux10, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        dx10_remain = end10[0] - flux10.getPos()[0] + R  #do I keep "-4" or not --> which part should be aligned? 
        
        n = int(-dx10_remain/70)+1
        self.create_air_bridges(n, flux10.getPos(), -90, 70)
        CPW_straight(self, flux10, length=-dx10_remain, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        CPW_bend(self, angle=90, radius=R, structure=flux10, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)
        dy10_final = end10[1] - flux10.getPos()[1]-Q
        
        
        CPW_straight(self, flux10, length=dy10_final, w=self.defaults["w"], s=self.defaults["s"], layer=self.layer)

        CPW_taper(self, flux10, length=T["length"], w0=self.defaults["w"], s0=self.defaults["s"], w1=T["w_final"], s1=T["s_final"], layer=self.layer)

        
        #Get current position and direction
        end_rec = flux10.getPos()
        angle_deg = flux10.direction
        angle_rad = math.radians(angle_deg)

        CPW_straight(self,flux10,length=bh1,w=T["w_final"],s=bw1,layer="BUSMAIN")

        #Offset forward by e.g. 5 microns to place rectangle ahead of taper
        dx = 6 * math.cos(angle_rad)
        dy = 5 * math.sin(angle_rad)

        #final two rectangles
        insert10_point_base_small = [flux10.getPos()[0]-T["w_final"]/2-T["s_final"],flux10.getPos()[1]]
        #in json this is base small
        
        self.add(dxf.rectangle(insert= insert10_point_base_small, width = bw1,  height = bh1, halign= "LEFT", valign="BOTTOM", rotation=0))
        insert10_point_base_large = [flux10.getPos()[0]-bw2/2,flux10.getPos()[1]+bh1]
        self.add(dxf.rectangle(insert= insert10_point_base_large, width = bw2,  height = bh2, halign= "MIDDLE", valign="BOTTOM",rotation=360))
        
    ##
    # Create SQUIDs (superconducting quantum interference devices) for flux-tunable transmon qubits between rectanglemon
    # pad and the dc flux line bias. No inputs and outputs, intended to be private.
    # Requirements: qubits and bus resonator initialized    
    def _create_squid_loops(self):

        # Initialize parameters from JSON file
        try:
            squid_params = self.config['squid_loops']
            notch_width = squid_params['notch_width']
            notch_length = squid_params['notch_length']
            extra_rect_length = squid_params['extra_rect_length']
            base_length = squid_params["base_length"]
            base_width=squid_params["base_width"]
            fork_width=squid_params["fork_width"]
            handle_width = squid_params["handle_width"]
            handle_length_top = squid_params["handle_length_top"]
            handle_length_bottom = squid_params["handle_length_bottom"]
            clearance = squid_params["loop_clearance"]

        except KeyError as e:
            raise KeyError(f"Missing key in 'squidloops' section of JSON: {e}") 
        

        try:
            j_params = self.config['junctions']
            jtotal_length = j_params['total_length']
            jgap_length = j_params['gap_length']
            jfinger_length = j_params['finger_length']
            jtaper_width_long = j_params['taper_width_long']
            jtaper_width_short_left = j_params['taper_width_short_left']
            jtaper_width_short_right = j_params['taper_width_short_right']
            jtaper_length = jtotal_length - jgap_length - jfinger_length
            jpad_length = j_params['pad_length']
            jpad_width = j_params['pad_width']


        except KeyError as e:
            raise KeyError(f"Missing key in 'junctions' section of JSON: {e}") 


        # Get qubit parameters to position SQUID loops correctly
        try:
            qubit_params = self.config['qubits']
            qubit_widths = qubit_params['qubit_widths']
            qubit_cap_gap = qubit_params['capacitor_gap']
        except KeyError as e:
            raise KeyError(f"Missing key in 'qubits' section of JSON: {e}")

        

        for QubitNum in self.qubits:
            qubit_width = qubit_widths[QubitNum]

            extra_rect_width = qubit_width + 2*qubit_cap_gap
            
            top_y_shift = notch_length+1.55+2
            bottom_y_shift = notch_length+4.35
            junc_loc = self.bus[QubitNum]['qubit']
            extra_rect = m.Structure(self,[junc_loc[0],junc_loc[1]-clearance-qubit_params["capacitor_lengths"][QubitNum]+qubit_params["external_rounding_radius"]],-90)


            qubit_structure_bottom = m.Structure(self, [junc_loc[0],junc_loc[1]-qubit_params["capacitor_lengths"][QubitNum]-clearance-extra_rect_length+notch_length-bottom_y_shift], direction=90)
            qubit_structure_top = m.Structure(self,[junc_loc[0],junc_loc[1]-qubit_params["capacitor_lengths"][QubitNum]-clearance+20+top_y_shift],direction=270)
            
            self.add(RoundRect([junc_loc[0]-extra_rect_width/2,junc_loc[1]-qubit_params["capacitor_lengths"][QubitNum]-clearance-notch_length],extra_rect_width/2-notch_width/2,notch_length,qubit_params["external_rounding_radius"],layer = "BUSMAIN",roundCorners = [1,0,0,0]))
            self.add(RoundRect([junc_loc[0]+notch_width/2,junc_loc[1]-qubit_params["capacitor_lengths"][QubitNum]-clearance-notch_length],extra_rect_width/2-notch_width/2,notch_length,qubit_params["external_rounding_radius"],layer = "BUSMAIN",roundCorners = [0,1,0,0]))
            

            #Create pads
            bottom_pad_start = list(qubit_structure_bottom.getPos())
            bottom_pad_direction = qubit_structure_bottom.direction
            top_pad_start = list(qubit_structure_top.getPos())
            top_pad_direction = qubit_structure_top.direction
            CPW_stub_open(self,qubit_structure_bottom,length=jpad_length,w=jpad_width,s=0,layer="SEB1")
            CPW_stub_open(self,qubit_structure_top,length=jpad_length,w=jpad_width,s=0,layer="SEB1") 
            self._add_jj_port_support(
                QubitNum,
                "negative",
                bottom_pad_start,
                bottom_pad_direction,
                jpad_length,
                jpad_width,
                -int(QubitNum)
            )
            self._add_jj_port_support(
                QubitNum,
                "positive",
                top_pad_start,
                top_pad_direction,
                jpad_length,
                jpad_width,
                int(QubitNum)
            )

            qubit_structure_bottom = m.Structure(self,[qubit_structure_bottom.getPos()[0],qubit_structure_bottom.getPos()[1]-.02],90)
            qubit_structure_top = m.Structure(self,[qubit_structure_top.getPos()[0],qubit_structure_top.getPos()[1]+.02],270)
            

            #Create handle
            CPW_stub_open(self,qubit_structure_bottom,length=handle_length_bottom,w = handle_width, s = 0,layer="JUNCTION_SQUID")
            CPW_stub_open(self,qubit_structure_top,length=handle_length_top,w = handle_width, s = 0,layer="JUNCTION_SQUID")

            #Create base
            CPW_stub_open(self,qubit_structure_top,length=base_length,w=base_width,s=0,layer="JUNCTION_SQUID")
            qubit_structure_bottom_offset = m.Structure(self, [qubit_structure_bottom.getPos()[0]+fork_width+jtotal_length,qubit_structure_bottom.getPos()[1]],90)
            CPW_stub_open(self,qubit_structure_bottom_offset,length=base_length,w=base_width,s=0,layer="JUNCTION_SQUID")

            baseToBase = qubit_structure_top.getPos()[1]-qubit_structure_bottom_offset.getPos()[1]

            #Create fork
            CPW_straight(self,qubit_structure_top,length=(baseToBase+jtaper_width_long)/2,w=base_width-2*fork_width,s=fork_width,layer="JUNCTION_SQUID")
            CPW_straight(self,qubit_structure_bottom_offset,length=(baseToBase+jtaper_width_long)/2,w=base_width-2*fork_width,s=fork_width,layer="JUNCTION_SQUID")

            #Create junctions
            left_junction = m.Structure(self,[qubit_structure_top.getPos()[0]-base_width/2 + fork_width,qubit_structure_top.getPos()[1]+jtaper_width_long/2],direction=0)
            Strip_taper(self,left_junction,length=jtaper_length,w0=jtaper_width_long,w1=jtaper_width_short_left,layer="JUNCTION_SQUID")
            Strip_straight(self,left_junction,length = jfinger_length,w=jtaper_width_short_left,layer="JUNCTION_SQUID")

            right_junction = m.Structure(self,[qubit_structure_top.getPos()[0]+base_width/2,qubit_structure_top.getPos()[1]+jtaper_width_long/2],direction=0)
            Strip_taper(self,right_junction,length=jtaper_length,w0=jtaper_width_long,w1=jtaper_width_short_right,layer="JUNCTION_SQUID")
            Strip_straight(self,right_junction,length = jfinger_length,w=jtaper_width_short_right,layer="JUNCTION_SQUID")

            #Create uncdercut layer
            left_junction_undercut = m.Structure(self,[qubit_structure_top.getPos()[0]-base_width/2 + fork_width,qubit_structure_top.getPos()[1]+jtaper_width_long/2],direction=0)
            Strip_taper(self,left_junction_undercut,length=jtaper_length,w0=jtaper_width_long,w1=jtaper_width_short_left,layer="UNDERCUT_SQUID")
            Strip_straight(self,left_junction_undercut,length = jfinger_length + jgap_length,w=jtaper_width_short_left,layer="UNDERCUT_SQUID")

            right_junction_undercut = m.Structure(self,[qubit_structure_top.getPos()[0]+base_width/2,qubit_structure_top.getPos()[1]+jtaper_width_long/2],direction=0)
            Strip_taper(self,right_junction_undercut,length=jtaper_length,w0=jtaper_width_long,w1=jtaper_width_short_right,layer="UNDERCUT_SQUID")
            Strip_straight(self,right_junction_undercut,length = jfinger_length + jgap_length,w=jtaper_width_short_right,layer="UNDERCUT_SQUID")
            
            self.structures.append(extra_rect)
            self.structures.append(qubit_structure_bottom)
            self.structures.append(qubit_structure_top)
            self.structures.append(left_junction)
            self.structures.append(right_junction)
            self.structures.append(right_junction_undercut)
            self.structures.append(left_junction_undercut)
    

    ### Creates a wire bond path for a launchpad given a launchpad 
    # Inputs: launchpad_struct
    #          - Desc: Launchpad for which a wire bond path is desired 
    #          - Type: Structure
    ###

    def _create_Launchpad_wireBondPad(self, launchpad_struct):
        # Rectangles size set from bottom left corner of shape, location set from bottom left corner of chip

        loc = launchpad_struct.getPos()
        dir = launchpad_struct.direction

        # Adjust location to account for pad size and orientation
        if dir == 0: # "pointing" right
            loc = [loc[0] - 350, loc[1] - 80]
            length = self.WIRE_BOND_PAD_WIDTH_um
            width = self.WIRE_BOND_PAD_LENGTH_um

        if dir == 180: # "pointing" left
            loc = [loc[0] + 150, loc[1] - 80]
            length = self.WIRE_BOND_PAD_WIDTH_um
            width = self.WIRE_BOND_PAD_LENGTH_um

        if dir == 90: # "pointing" up
            loc = [loc[0] - 80, loc[1] - 350]
            length = self.WIRE_BOND_PAD_LENGTH_um
            width = self.WIRE_BOND_PAD_WIDTH_um

        if dir == -90: # "pointing" down
            loc = [loc[0] - 80, loc[1] + 150]
            length = self.WIRE_BOND_PAD_LENGTH_um
            width = self.WIRE_BOND_PAD_WIDTH_um

        self.add(RoundRect(loc, width, length, 0, roundCorners=[0,0,0,0], layer='WIRE_BOND_PAD'))


    ### Create a fork for purcell filter 
    # Inputs: structure
    #          - Desc: Structure to attach to
    #          - Type: Structure
    #         taper_l
    #          - Desc: length of taper (um)
    #          - Type: int
    #         knuckle_l
    #          - Desc: length of "knuckle", or straight section immediately ajdacent to thick end of taper (um)
    #          - Type: int
    #         w0
    #          - Desc: Thickness of narrow end of taper (um). 
    #          - Type: int
    #         w1
    #          - Desc: Thickness of wide end of taper (um). If not specified, will be set by fork_w * N_forks + ()
    #          - Type: int
    #         N
    #          - Desc: Number of prongs on left side (must be >= 1)
    #                   Example:
    #                       - N=1: 1 prong on left and 1 prong "under" on right
    #                       - N=2: 2 prongs on left and 1 prong in between on right
    #                       - N=3: 3 prongs on left and 2 prong in between on right
    #          - Type: int
    #         prong_w
    #          - Desc: length of each prong (um)
    #          - Type: int
    #         prong_l
    #          - Desc: width of each prong (um) 
    #          - Type: int
    #         prong_s
    #          - Desc: gap between the left-side and right-side prongs (um) 
    #          - Type: int
    ###

    def _create_fork(self, structure, taper_l=None, knuckle_l=None, w0=None, w1=None, s0=None, s1=None, N=None, prong_w=None, prong_l=None, prong_s=None):
        N_prongs = (2*N - 1)
        if N == 1:
            N_prongs = 2
        if s1 is None:
            s1 = s0
    
        # Value checks before continuing
        if ((w1 <= prong_w * N_prongs and N >= 2) or (w1 <= prong_w * 2 and N == 1)):
            raise ValueError("Prong width is too thick/high, either there is no space for a gap between the conductors or the prongs will overlap the conductor.")
        if (N < 1):
            raise ValueError("N must be 1 or greater")
        

        #* Draw section leading into prongs #####################################################
        # Create taper
        CPW_taper(self, structure, length=taper_l, w0=w0, w1=w1, s0=s0, s1=s1, layer=self.layer)
        # "knuckle," or length of the straight section immediately adjacent to thick end of taper
        CPW_straight(self, structure, length=knuckle_l, w=w1, s=s1)

        #* Draw prongs ##########################################################################
        # Gap between long side of prongs = width of knuckle - total widths of prongs / # gaps
        prong_gap = (w1 - (N_prongs * prong_w)) / (N_prongs - 1) # gaps = # prongs - 1
        
        left = True # Track whether on left fork prong or not
        # Print prongs down the line by making N-1 gaps as well as two gaps on top and bottom for the taper ends
        for i in range(N_prongs+1):
            # Gap above and below capacitor
            if i == 0: # Gap above
                # Shift structure to starting point @ top
                self._shift_struct(structure, distance=w1/2 + s1/2, up=True)
                CPW_stub_open(self, structure, length=prong_l + prong_s, w=s1, s=0)

                # Shift structure to right height for row loop
                self._shift_struct(structure, distance=s1/2 - prong_gap/2, up=False)

            elif i == N_prongs: # Gap below
                self._shift_struct(structure, distance=(prong_w + prong_gap) / 2, up=False)
                if left:
                    CPW_stub_open(self, structure, length=prong_s, w=prong_w, s=0)
                    structure.shiftPos(distance=-prong_s)
                else:
                    structure.shiftPos(distance=prong_l)
                    CPW_stub_open(self, structure, length=prong_s, w=prong_w, s=0)
                    structure.shiftPos(distance=-(prong_l + prong_s))
                self._shift_struct(structure, distance=(prong_w + prong_gap) / 2, up=True)

                self._shift_struct(structure, distance=s1/2 + prong_gap/2 + prong_w, up=False)
                CPW_stub_open(self, structure, length=prong_l + prong_s, w=s1, s=0)

                # Shift back to middle to continue printing
                self._shift_struct(structure, distance=w1/2 + s1/2, up=True)
            else: # Gaps between
                # Shift down
                self._shift_struct(structure, distance=(prong_w + prong_gap) / 2, up=False)

                if left:
                    CPW_stub_open(self, structure, length=prong_s, w=prong_w, s=0)
                    structure.shiftPos(distance=-prong_s)
                else:
                    structure.shiftPos(distance=prong_l)
                    CPW_stub_open(self, structure, length=prong_s, w=prong_w, s=0)
                    structure.shiftPos(distance=-(prong_l + prong_s))

                self._shift_struct(structure, distance=(prong_w + prong_gap) / 2, up=False)

                CPW_stub_open(self, structure, length=prong_l + prong_s, w=prong_gap, s=0)
            # punt back to starting position
            if not i == N_prongs:
                structure.shiftPos(distance=-(prong_l + prong_s), angle=0)
            left = not left


        # * Draw section leading out of prongs ####################################################
        CPW_straight(self, structure, length=knuckle_l, w=w1, s=s1) # "knuckle," or length of the straight section immediately adjacent to taper
        CPW_taper(self, structure, length=taper_l, w0=w1, w1=w0, s0=s1, s1=s0, layer=self.layer)


    def _shift_struct(self, structure, distance, up=True):
        sign = 1
        if not up:
            sign = -1
        structure.direction -= sign * 90
        structure.shiftPos(distance=distance, angle=0)
        structure.direction += sign * 90



#### Test data for the class. Feel free to comment out

cpw_w = m.Wafer("qrab(SQUID)", 'DXF/', 5e3, 5e3, padding = 2.5e3, waferDiameter=m.waferDiameters['2in'], 
                
        sawWidth=200, frame = 1, solid = 0, multiLayer = 1)

cpw_w.SetupLayers([
    ['BASEMETAL', 4],
    ['BUSMAIN', 3]
])

cpw_w.init()

cpw_w.DicingBorder()


TestCPWChip = QLRO_bus_resonator(wafer = cpw_w, chipID="Draft", layer="BUSMAIN")
TestCPWChip.save(cpw_w, drawCopyDXF=True, dicingBorder=False, center = True)
