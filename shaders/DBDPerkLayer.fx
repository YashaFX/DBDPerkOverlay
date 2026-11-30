/*------------------.
| :: Description :: |
'-------------------/

    DBD Perk Layer (version 1.0)

    Based on Layer.fx by CeeJay.dk (MIT), v0.2 by seri14 & Marot Satil.

    Draws DBDPerkLayer.png (written by DBDPerkLayer.exe) on top of the game.
    The PNG is generated at screen resolution and sampled 1:1.
    Auto-refresh: ReShade loads "source" textures only when effects are (re)compiled,
    so DBDPerkLayer.exe writes the PNG, bumps the "// rev" line below and presses
    the Effect reload key, which it also sets in ReShade.ini ([INPUT] KeyReload).
    No manual reload is needed.
*/

// rev 0

#include "ReShade.fxh"

uniform float PerkLayer_Opacity <
    ui_type = "slider";
    ui_label = "Opacity";
    ui_min = 0.0; ui_max = 1.0; ui_step = 0.01;
> = 1.0;

uniform float2 PerkLayer_Offset <
    ui_type = "drag";
    ui_label = "Fine offset (pixels)";
    ui_tooltip = "Nudge the whole layer if it is a few pixels off.";
    ui_min = -200.0; ui_max = 200.0; ui_step = 1.0;
> = float2(0.0, 0.0);

texture PerkLayer_Tex < source = "DBDPerkLayer.png"; >
{
    Width  = BUFFER_WIDTH;
    Height = BUFFER_HEIGHT;
    Format = RGBA8;
};

sampler PerkLayer_Sampler
{
    Texture   = PerkLayer_Tex;
    AddressU  = BORDER;
    AddressV  = BORDER;
    MagFilter = POINT;
    MinFilter = POINT;
};

float4 PS_PerkLayer(float4 pos : SV_Position, float2 uv : TEXCOORD) : SV_Target
{
    const float4 back  = tex2D(ReShade::BackBuffer, uv);
    const float4 layer = tex2D(PerkLayer_Sampler, uv - PerkLayer_Offset * BUFFER_PIXEL_SIZE);
    return float4(lerp(back.rgb, layer.rgb, layer.a * PerkLayer_Opacity), back.a);
}

technique DBDPerkLayer < ui_label = "DBD Perk Layer"; ui_tooltip = "Survivor perks next to HUD portraits"; >
{
    pass
    {
        VertexShader = PostProcessVS;
        PixelShader  = PS_PerkLayer;
    }
}
